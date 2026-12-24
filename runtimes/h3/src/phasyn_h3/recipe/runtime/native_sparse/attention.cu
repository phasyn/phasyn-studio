// BF16 non-causal forward attention for one variable-length segment.
// Only target video queries use the sparse route. Text, audio and reference
// queries run dense over every live key, in the original Hilbert tile order.
#include "ordering.cuh"
#include "routing.cuh"

namespace {

struct Tensors {
  const bf16* src[3];
  int stride[3];
  bf16* out;
  int out_stride;
  const int* row_order;

  __device__ int physical(int logical) const {
    return row_order ? row_order[logical] : logical;
  }
};

// Initially pack all live rows, putting the video portion in Hilbert order.
// After dense attention and content ranking, overwrite just the video rows
// of raster and content heads. Always gather from the original Q/K/V.
template <bool Reorder>
__global__ void pack(Batch batch, Tensors tensors) {
  const int head = blockIdx.y, side = blockIdx.z;
  const int row = blockIdx.x * 16 + (threadIdx.x >> 4);
  if (row >= (Reorder ? batch.sparse : batch.rows)) return;
  int logical = row;
  if constexpr (Reorder) {
    if (batch.kind[head] == Hilbert) return;
    if (batch.kind[head] == Content) logical = batch.order(head, side != 0)[row];
  } else if (row < batch.sparse) {
    logical = batch.hilbert[row];
  }
  const int channel = (threadIdx.x & 15) * 8;
  const int physical = tensors.physical(logical);
  const bf16* src = tensors.src[side] + size_t(physical) * tensors.stride[side] + head * D + channel;
  bf16* dst = batch.plane(head, side) + size_t(row) * D + channel;
  *reinterpret_cast<uint4*>(dst) = *reinterpret_cast<const uint4*>(src);
}

struct KvTile {
  const bf16 *keys, *values;
  int r0, r_end;
  const float* bias;
  const uint32_t* skip;
};

template <bool Video>
__global__ void __launch_bounds__(128, 2) attend(Batch batch, Routing route, Tensors tensors) {
  __shared__ __align__(128) uint8_t smem[3 * TileBytes];
  const uint32_t sQ = smem_addr(smem), sK = sQ + TileBytes, sV = sK + TileBytes;
  const int lane = threadIdx.x & 31, warp = threadIdx.x >> 5;
  const int head = blockIdx.y;
  const int q0 = blockIdx.x * Tile + (Video ? 0 : batch.sparse);
  const int q_end = min(q0 + Tile, Video ? batch.sparse : batch.rows);
  const int start = Video ? batch.sparse : 0;
  const int context = (batch.rows - start + Tile - 1) / Tile;
  const int exact = Video ? batch.topk[head] : 0;
  const int summaries = Video && exact < batch.tiles ? (batch.tiles + Tile - 1) / Tile : 0;
  const int ntiles = exact + context + summaries;
  const int row = head * batch.tiles + blockIdx.x;
  const bf16* keys = batch.plane(head, 1);
  const bf16* values = batch.plane(head, 2);
  auto tile = [&](int j) -> KvTile {
    if (j < exact) {
      const int index = route.selected[row * batch.tiles + j];
      return {keys, values, index * Tile, batch.sparse, nullptr, nullptr};
    }
    j -= exact;
    if (j < context) return {keys, values, start + j * Tile, batch.rows, nullptr, nullptr};
    const int offset = head * batch.tiles;
    return {route.key + offset * D, route.value + offset * D, (j - context) * Tile,
            batch.tiles, route.bias + offset, route.mask + row * route.words};
  };

  KvTile cur = tile(0);
  load_tile(sQ, batch.plane(head, 0), q0, q_end);
  load_tile(sK, cur.keys, cur.r0, cur.r_end);
  cp_async_commit();
  cp_async_wait<0>();
  __syncthreads();

  Query query;
  query.read(sQ);
  float o[16][4] = {};
  float m0 = -INFINITY, m1 = -INFINITY, l0 = 0.f, l1 = 0.f;

  for (int jt = 0; jt < ntiles; ++jt) {
    const int j0 = cur.r0, kv_end = cur.r_end;
    load_tile(sV, cur.values, j0, kv_end);
    cp_async_commit();
    float s[8][4] = {};
    query.scores(sK, s);
    __syncthreads();
    const bool more = jt + 1 < ntiles;
    const KvTile nxt = more ? tile(jt + 1) : cur;
    if (more) load_tile(sK, nxt.keys, nxt.r0, nxt.r_end);
    cp_async_commit();

    // mask keys past the segment end (only the last tile can be partial)
    if (j0 + Tile > kv_end) {
#pragma unroll
      for (int nb = 0; nb < 8; ++nb) {
        const int c = j0 + nb * 8 + (lane & 3) * 2;
        if (c >= kv_end) { s[nb][0] = -INFINITY; s[nb][2] = -INFINITY; }
        if (c + 1 >= kv_end) { s[nb][1] = -INFINITY; s[nb][3] = -INFINITY; }
      }
    }
    if (Video && cur.bias) {
      // virtual keys: add the log-mass, drop the ones whose tile was attended exactly
#pragma unroll
      for (int nb = 0; nb < 8; ++nb) {
        const int c = j0 + nb * 8 + (lane & 3) * 2;
#pragma unroll
        for (int e = 0; e < 2; ++e) {
          const int key = c + e;
          const bool use = key < kv_end && !((cur.skip[key >> 5] >> (key & 31)) & 1u);
          const float b = use ? cur.bias[key] : -INFINITY;
          s[nb][e] += b;
          s[nb][2 + e] += b;
        }
      }
    }
    // online softmax (rows g = lane/4 and g+8)
    float mx0 = m0, mx1 = m1;
#pragma unroll
    for (int nb = 0; nb < 8; ++nb) {
      mx0 = fmaxf(mx0, fmaxf(s[nb][0], s[nb][1]));
      mx1 = fmaxf(mx1, fmaxf(s[nb][2], s[nb][3]));
    }
    mx0 = fmaxf(mx0, __shfl_xor_sync(0xffffffffu, mx0, 1));
    mx0 = fmaxf(mx0, __shfl_xor_sync(0xffffffffu, mx0, 2));
    mx1 = fmaxf(mx1, __shfl_xor_sync(0xffffffffu, mx1, 1));
    mx1 = fmaxf(mx1, __shfl_xor_sync(0xffffffffu, mx1, 2));
    const float a0 = fast_exp2((m0 - mx0) * ScaleLog2);
    const float a1 = fast_exp2((m1 - mx1) * ScaleLog2);
    m0 = mx0;
    m1 = mx1;
    const float ms0 = mx0 * ScaleLog2, ms1 = mx1 * ScaleLog2;
    float rs0 = 0.f, rs1 = 0.f;
#pragma unroll
    for (int nb = 0; nb < 8; ++nb) {
      s[nb][0] = fast_exp2(fmaf(s[nb][0], ScaleLog2, -ms0));
      s[nb][1] = fast_exp2(fmaf(s[nb][1], ScaleLog2, -ms0));
      s[nb][2] = fast_exp2(fmaf(s[nb][2], ScaleLog2, -ms1));
      s[nb][3] = fast_exp2(fmaf(s[nb][3], ScaleLog2, -ms1));
      rs0 += s[nb][0] + s[nb][1];
      rs1 += s[nb][2] + s[nb][3];
    }
    l0 = l0 * a0 + rs0;  // per-thread partial; quad-reduced at the end
    l1 = l1 * a1 + rs1;
#pragma unroll
    for (int i = 0; i < 16; ++i) {
      o[i][0] *= a0; o[i][1] *= a0;
      o[i][2] *= a1; o[i][3] *= a1;
    }

    cp_async_wait<1>();  // V(j) landed (K(j+1) may still be in flight)
    __syncthreads();
    // O += P V
#pragma unroll
    for (int kk = 0; kk < 4; ++kk) {  // 16 keys per k-step
      const uint32_t pa0 = pack_bf16(s[2 * kk][0], s[2 * kk][1]);
      const uint32_t pa1 = pack_bf16(s[2 * kk][2], s[2 * kk][3]);
      const uint32_t pa2 = pack_bf16(s[2 * kk + 1][0], s[2 * kk + 1][1]);
      const uint32_t pa3 = pack_bf16(s[2 * kk + 1][2], s[2 * kk + 1][3]);
#pragma unroll
      for (int db = 0; db < 16; db += 2) {
        uint32_t b0, b1, b2, b3;
        const int r = kk * 16 + (lane & 15);
        const int ch = db + (lane >> 4);
        ldsm_x4_t(b0, b1, b2, b3, sV + swz(r, ch));
        mma16816(o[db], pa0, pa1, pa2, pa3, b0, b1);
        mma16816(o[db + 1], pa0, pa1, pa2, pa3, b2, b3);
      }
    }
    cp_async_wait<0>();  // K(j+1) landed
    __syncthreads();     // V reads done before the next V load; K(j+1) visible
    cur = nxt;
  }

  l0 += __shfl_xor_sync(0xffffffffu, l0, 1);
  l0 += __shfl_xor_sync(0xffffffffu, l0, 2);
  l1 += __shfl_xor_sync(0xffffffffu, l1, 1);
  l1 += __shfl_xor_sync(0xffffffffu, l1, 2);
  const float inv0 = 1.0f / l0, inv1 = 1.0f / l1;
  const int g = lane >> 2, tq = lane & 3;
  const int r0 = q0 + warp * 16 + g, r1 = r0 + 8;

  auto destination = [&](int r) -> bf16* {
    if (r >= q_end) return nullptr;
    if constexpr (Video) {
      if (batch.kind[head] == Hilbert) r = batch.hilbert[r];
      else if (batch.kind[head] == Content) r = batch.order(head, 0)[r];
    }
    return tensors.out + size_t(tensors.physical(r)) * tensors.out_stride + head * D;
  };
  bf16* dst0 = destination(r0);
  bf16* dst1 = destination(r1);
#pragma unroll
  for (int db = 0; db < 16; ++db) {
    const int c = db * 8 + tq * 2;
    if (dst0) *reinterpret_cast<__nv_bfloat162*>(dst0 + c) = __floats2bfloat162_rn(o[db][0] * inv0, o[db][1] * inv0);
    if (dst1) *reinterpret_cast<__nv_bfloat162*>(dst1 + c) = __floats2bfloat162_rn(o[db][2] * inv1, o[db][3] * inv1);
  }
}

// Process at most eight heads at once. After sorting, the query and key maps
// remain live, while the routing lanes recycle all landmark storage.
struct Workspace {
  int width, tiles;
  Arena scratch;
  bf16* data;
  int* maps;
  Arena other;
  Grouping group;
  Routing route;
  size_t bytes;

  Workspace(void* memory, int rows, int sparse, int heads)
      : width(heads < 8 ? heads : 8), tiles((sparse + Tile - 1) / Tile),
        scratch{static_cast<uint8_t*>(memory)},
        data(scratch.take<bf16>(size_t(width) * 3 * rows * D)),
        maps(scratch.take<int>(width * 2 * sparse)),
        other(scratch),
        group(scratch, width, sparse),
        route(other, width, tiles) {
    bytes = scratch.used > other.used ? scratch.used : other.used;
  }
};

bool valid(int rows, int sparse, int heads) {
  return sparse > 0 && sparse <= MaxTiles * Tile && rows >= sparse && rows <= INT32_MAX - Tile &&
         heads > 0 && heads <= 65535;
}

bool aligned(const void* ptr, size_t alignment) {
  return ptr && reinterpret_cast<uintptr_t>(ptr) % alignment == 0;
}

// Report launch failures at submission time. The stream owner checks
// asynchronous execution errors and keeps the input and scratch storage alive.
#define LAUNCH(...)                                    \
  do {                                                 \
    __VA_ARGS__;                                       \
    const auto status = cudaGetLastError();            \
    if (status != cudaSuccess) return status;          \
  } while (false)

int run(cudaStream_t stream, Tensors tensors, Batch batch, int count, const Workspace& work) {
  const dim3 tiles(batch.tiles, count);
  const int sides = count * 2;
  LAUNCH(pack<false><<<dim3((batch.rows + 15) / 16, count, 3), 256, 0, stream>>>(batch, tensors));
  if (batch.rows > batch.sparse) {
    const int ctx = (batch.rows - batch.sparse + Tile - 1) / Tile;
    LAUNCH(attend<false><<<dim3(ctx, count), 128, 0, stream>>>(batch, work.route, tensors));
  }
  LAUNCH(second_moment<<<dim3(16, sides), 256, 0, stream>>>(batch, work.group));
  LAUNCH(landmarks<<<dim3(Landmarks, sides), 128, 0, stream>>>(batch, work.group));
  LAUNCH(landmark_gram<<<dim3(Landmarks / GramRows, sides), 256, 0, stream>>>(batch, work.group));
  LAUNCH(rank_landmarks<<<sides, 256, 0, stream>>>(batch, work.group));
  LAUNCH(ordered_probes<<<dim3(Landmarks, sides), 128, 0, stream>>>(batch, work.group));
  LAUNCH(assign_rank<<<dim3(batch.tiles, sides), 128, 0, stream>>>(batch, work.group));
  LAUNCH(sort_rows<<<sides, 256, 0, stream>>>(batch, work.group));
  LAUNCH(pack<true><<<dim3((batch.sparse + 15) / 16, count, 3), 256, 0, stream>>>(batch, tensors));
  LAUNCH(tile_means<<<tiles, 128, 0, stream>>>(batch, work.route));
  LAUNCH(head_anchor<<<count, 128, 0, stream>>>(batch, work.route));
  LAUNCH(summarize<<<tiles, 256, 0, stream>>>(batch, work.route));
  LAUNCH(select_tiles<<<tiles, 256, 0, stream>>>(batch, work.route));
  LAUNCH(attend<true><<<tiles, 128, 0, stream>>>(batch, work.route, tensors));
  return cudaSuccess;
}

#undef LAUNCH

}  // namespace

extern "C" size_t phasyn_workspace(int rows, int sparse, int heads) {
  return valid(rows, sparse, heads) ? Workspace(nullptr, rows, sparse, heads).bytes : 0;
}

// The caller validates the contents of the device arrays before upload.
// kind and topk have one entry per head, with topk in [1, ceil(sparse/64)].
// hilbert and optional row_order permute the sparse and live rows respectively.
// Q/K/V have contiguous [heads, 128] planes, with row strides in BF16 elements.
extern "C" int phasyn_sparse_mapped(void* stream, const void* q, const void* k, const void* v, void* out,
                                    int rows, int sparse, int heads, const int* kind, const int* topk,
                                    const int* hilbert, void* workspace, size_t bytes, const int* row_order,
                                    int q_stride, int k_stride, int v_stride) {
  if (!valid(rows, sparse, heads) || !aligned(workspace, 16) || !aligned(q, 16) || !aligned(k, 16) ||
      !aligned(v, 16) || !aligned(out, 16) || !aligned(kind, 4) || !aligned(topk, 4) || !aligned(hilbert, 4) ||
      (row_order && !aligned(row_order, 4)) || q_stride < heads * D || k_stride < heads * D ||
      v_stride < heads * D || ((q_stride | k_stride | v_stride) & 7)) return cudaErrorInvalidValue;
  const Workspace work(workspace, rows, sparse, heads);
  if (bytes < work.bytes) return cudaErrorInvalidValue;
  for (int first = 0; first < heads; first += work.width) {
    const int count = heads - first < work.width ? heads - first : work.width;
    const int off = first * D;
    const Tensors tensors{{static_cast<const bf16*>(q) + off, static_cast<const bf16*>(k) + off,
                           static_cast<const bf16*>(v) + off},
                          {q_stride, k_stride, v_stride}, static_cast<bf16*>(out) + off, heads * D, row_order};
    const Batch batch{rows, sparse, work.tiles, kind + first, topk + first, hilbert, work.data, work.maps};
    const int rc = run(static_cast<cudaStream_t>(stream), tensors, batch, count, work);
    if (rc != cudaSuccess) return rc;
  }
  return cudaSuccess;
}

extern "C" int phasyn_sparse(void* stream, const void* q, const void* k, const void* v, void* out, int rows,
                             int sparse, int heads, const int* kind, const int* topk, const int* hilbert,
                             void* workspace, size_t bytes) {
  if (!valid(rows, sparse, heads)) return cudaErrorInvalidValue;
  const int stride = heads * D;
  return phasyn_sparse_mapped(stream, q, k, v, out, rows, sparse, heads, kind, topk, hilbert, workspace,
                              bytes, nullptr, stride, stride, stride);
}
