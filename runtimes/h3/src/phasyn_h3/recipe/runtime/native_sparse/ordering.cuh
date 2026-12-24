#pragma once

#include "tiles.cuh"

namespace {

// Q and K are grouped independently. In each direction the second moment
// of the opposite tensor defines the similarity metric used for ordering.
constexpr int Samples = 1024;
constexpr int Landmarks = 512;
constexpr int GramRows = 16;

struct Grouping {
  float *moment, *unit, *probe, *gram;
  int* rank;
  bf16* ordered;
  uint16_t* code;

  Grouping(Arena& arena, size_t heads, int sparse) {
    const size_t sides = 2 * heads;
    moment = arena.take<float>(sides * D * D);
    unit = arena.take<float>(sides * Landmarks * D);
    probe = arena.take<float>(sides * Landmarks * D);
    gram = arena.take<float>(sides * Landmarks * Landmarks);
    rank = arena.take<int>(sides * Landmarks);
    ordered = arena.take<bf16>(sides * Landmarks * D);
    code = arena.take<uint16_t>(sides * sparse);
  }
};

__device__ int midpoint(int i, int count, int rows) {
  return (2 * i + 1) * rows / (2 * count);
}

// Each block computes a 32x32 submatrix. Keep the Hilbert sampling and
// accumulation order fixed across head batches.
__global__ void second_moment(Batch batch, Grouping work) {
  const int side = blockIdx.y;
  if (batch.kind[side / 2] != Content) return;
  const bf16* x = batch.plane(side / 2, 1 - side % 2);
  const int i = (blockIdx.x / 4) * 32 + (threadIdx.x >> 5) * 4;
  const int j = (blockIdx.x % 4) * 32 + (threadIdx.x & 31);
  float sum[4] = {};
  for (int r = 0; r < Samples; ++r) {
    const bf16* p = x + midpoint(r, Samples, batch.sparse) * D;
    const float y = ld_bf(p + j);
#pragma unroll
    for (int t = 0; t < 4; ++t) sum[t] += ld_bf(p + i + t) * y;
  }
#pragma unroll
  for (int t = 0; t < 4; ++t) work.moment[(side * D + i + t) * D + j] = sum[t] / Samples;
}

// Normalize each landmark in the metric C. The probe C u then ranks
// candidates by cosine similarity with a single dot product.
__global__ void landmarks(Batch batch, Grouping work) {
  const int o = blockIdx.y;
  if (batch.kind[o / 2] != Content) return;
  __shared__ float x[D], sm[4];
  const int m = blockIdx.x, d = threadIdx.x;
  const bf16* src = batch.plane(o / 2, o % 2) + midpoint(m, Landmarks, batch.sparse) * D;
  const float* c = work.moment + (o * D + d) * D;
  x[d] = ld_bf(src + d);
  __syncthreads();
  float w = 0.f;
#pragma unroll 8
  for (int j = 0; j < D; ++j) w += c[j] * x[j];
  const float inv = rsqrtf(fmaxf(block_reduce_sum<128>(w * x[d], sm), 1e-20f));
  work.unit[(o * Landmarks + m) * D + d] = x[d] * inv;
  work.probe[(o * Landmarks + m) * D + d] = w * inv;
}

// Gram matrix of the landmarks in the metric: work.gram[i][j] = w_i . u_j, GramRows rows i per CTA so that every u_j is read once.
// Grid (Landmarks / GramRows, n_heads * 2), 256 threads.
__global__ void landmark_gram(Batch batch, Grouping work) {
  if (batch.kind[blockIdx.y / 2] != Content) return;
  __shared__ float w[GramRows][D];
  const int i0 = blockIdx.x * GramRows, tid = threadIdx.x;
  const long o = blockIdx.y;
  for (int t = tid; t < GramRows * D; t += 256) w[t / D][t % D] = work.probe[(o * Landmarks + i0) * D + t];
  __syncthreads();
  for (int j = tid; j < Landmarks; j += 256) {
    const float* u = work.unit + (o * Landmarks + j) * D;
    float s[GramRows];
#pragma unroll
    for (int i = 0; i < GramRows; ++i) s[i] = 0.f;
    for (int d = 0; d < D; ++d) {
      const float x = u[d];
#pragma unroll
      for (int i = 0; i < GramRows; ++i) s[i] += w[i][d] * x;
    }
#pragma unroll
    for (int i = 0; i < GramRows; ++i) work.gram[(o * Landmarks + i0 + i) * Landmarks + j] = s[i];
  }
}

// Chain order of the landmarks: recursive bisection at the mean along the leading direction, all nodes of a level at
// once, in kernel space (power steps on the node's centred Gram matrix). rank[landmark] = position in the chain.
// Every thread owns two positions; a node is a run of positions [A, B). Grid (n_heads * 2), 256 threads.
__global__ void rank_landmarks(Batch batch, Grouping work) {
  if (batch.kind[blockIdx.x / 2] != Content) return;
  __shared__ int idx[Landmarks], nidx[Landmarks];
  __shared__ short A[Landmarks], B[Landmarks], nA[Landmarks], nB[Landmarks];
  __shared__ float p[Landmarks], q[Landmarks];
  const int tid = threadIdx.x;
  const float* G = work.gram + (long)blockIdx.x * Landmarks * Landmarks;
  for (int i = tid; i < Landmarks; i += 256) { idx[i] = i; A[i] = 0; B[i] = Landmarks; }
  __syncthreads();
  for (int dep = 0; dep < 12; ++dep) {
    // start from the node's first member, then two power steps
    for (int i = tid; i < Landmarks; i += 256) p[i] = G[(long)idx[i] * Landmarks + idx[A[i]]];
    __syncthreads();
    for (int it = 0; it < 3; ++it) {
      // centre p inside the node
      for (int i = tid; i < Landmarks; i += 256) {
        float m = 0.f;
        const int a = A[i], b = B[i];
        for (int j = a; j < b; ++j) m += p[j];
        q[i] = p[i] - m / (float)(b - a);
      }
      __syncthreads();
      if (it == 2) break;
      for (int i = tid; i < Landmarks; i += 256) {
        const int a = A[i], b = B[i];
        const float* g = G + (long)idx[i] * Landmarks;
        float mx = 0.f, s = 0.f;
        for (int j = a; j < b; ++j) {
          mx = fmaxf(mx, fabsf(q[j]));
          s += q[j] * g[idx[j]];
        }
        p[i] = mx > 0.f ? s / mx : 0.f;
      }
      __syncthreads();
    }
    // stable split: q <= 0 left
    for (int i = tid; i < Landmarks; i += 256) {
      const int a = A[i], b = B[i];
      const bool left = !(q[i] > 0.f);
      int before = 0, nl = 0;
      for (int j = a; j < b; ++j) {
        const bool l = !(q[j] > 0.f);
        nl += l;
        before += (j < i) && (l == left);
      }
      const int to = left ? a + before : a + nl + before;
      nidx[to] = idx[i];
      const bool whole = nl == 0 || nl == b - a;  // identical rows: nothing to split
      nA[to] = (short)(whole || left ? a : a + nl);
      nB[to] = (short)(whole || !left ? b : a + nl);
    }
    __syncthreads();
    for (int i = tid; i < Landmarks; i += 256) { idx[i] = nidx[i]; A[i] = nA[i]; B[i] = nB[i]; }
    __syncthreads();
  }
  int* r = work.rank + (long)blockIdx.x * Landmarks;
  for (int i = tid; i < Landmarks; i += 256) r[idx[i]] = i;
}

__global__ void ordered_probes(Batch batch, Grouping work) {
  const int o = blockIdx.y;
  if (batch.kind[o / 2] != Content) return;
  const int src = o * Landmarks + blockIdx.x;
  const int dst = o * Landmarks + work.rank[src];
  work.ordered[dst * D + threadIdx.x] = __float2bfloat16_rn(work.probe[src * D + threadIdx.x]);
}

// Assign a landmark rank to each row. Break ties by the smaller rank.
__global__ void __launch_bounds__(128, 2) assign_rank(Batch batch, Grouping work) {
  const int o = blockIdx.y;
  if (batch.kind[o / 2] != Content) return;
  __shared__ __align__(128) uint8_t smem[2 * TileBytes];
  const uint32_t sQ = smem_addr(smem), sK = sQ + TileBytes;
  const int lane = threadIdx.x & 31, warp = threadIdx.x >> 5;
  const int q0 = blockIdx.x * Tile, q_end = min(q0 + Tile, batch.sparse);
  const bf16* K = work.ordered + o * Landmarks * D;
  load_tile(sQ, batch.plane(o / 2, o % 2), q0, q_end);
  load_tile(sK, K, 0, Landmarks);
  cp_async_commit();
  cp_async_wait<0>();
  __syncthreads();
  Query query;
  query.read(sQ);
  float b0 = -INFINITY, b1 = -INFINITY;
  int i0 = Landmarks, i1 = Landmarks;
  for (int j0 = 0; j0 < Landmarks; j0 += Tile) {
    float s[8][4] = {};
    query.scores(sK, s);
    __syncthreads();
    if (j0 + 64 < Landmarks) load_tile(sK, K, j0 + 64, Landmarks);
    cp_async_commit();
#pragma unroll
    for (int nb = 0; nb < 8; ++nb) {
#pragma unroll
      for (int e = 0; e < 2; ++e) {
        const int m = j0 + nb * 8 + (lane & 3) * 2 + e;
        if (s[nb][e] > b0) { b0 = s[nb][e]; i0 = m; }
        if (s[nb][2 + e] > b1) { b1 = s[nb][2 + e]; i1 = m; }
      }
    }
    cp_async_wait<0>();
    __syncthreads();
  }
  // quad reduction (lanes of one row), ties to the smaller index
#pragma unroll
  for (int x = 1; x <= 2; x <<= 1) {
    const float o0 = __shfl_xor_sync(0xffffffffu, b0, x), o1 = __shfl_xor_sync(0xffffffffu, b1, x);
    const int n0 = __shfl_xor_sync(0xffffffffu, i0, x), n1 = __shfl_xor_sync(0xffffffffu, i1, x);
    if (o0 > b0 || (o0 == b0 && n0 < i0)) { b0 = o0; i0 = n0; }
    if (o1 > b1 || (o1 == b1 && n1 < i1)) { b1 = o1; i1 = n1; }
  }
  if ((lane & 3) == 0) {
    const int r0 = q0 + warp * 16 + (lane >> 2), r1 = r0 + 8;
    if (r0 < q_end) work.code[o * batch.sparse + r0] = (uint16_t)min(i0, Landmarks - 1);
    if (r1 < q_end) work.code[o * batch.sparse + r1] = (uint16_t)min(i1, Landmarks - 1);
  }
}

// Stable counting sort in Hilbert order. Each warp owns a contiguous
// chunk and receives disjoint output ranges for each landmark rank.
__global__ void sort_rows(Batch batch, Grouping work) {
  const int side = blockIdx.x;
  if (batch.kind[side / 2] != Content) return;
  __shared__ int cnt[Landmarks][8];
  const int tid = threadIdx.x, lane = tid & 31, warp = tid >> 5;
  const int ns = batch.sparse;
  const uint16_t* c = work.code + side * ns;
  int* out = batch.order(side / 2, side % 2);
  const int chunk = (ns + 7) / 8, a = warp * chunk, b = min(a + chunk, ns);
  for (int i = tid; i < Landmarks * 8; i += 256) cnt[i >> 3][i & 7] = 0;
  __syncthreads();
  for (int r = a + lane; r < b; r += 32) atomicAdd(&cnt[c[r]][warp], 1);
  __syncthreads();
  // exclusive scan in (code, chunk) order
  if (tid == 0) {
    int s = 0;
    for (int m = 0; m < Landmarks; ++m)
      for (int w = 0; w < 8; ++w) { const int n = cnt[m][w]; cnt[m][w] = s; s += n; }
  }
  __syncthreads();
  for (int r = a; r < b; r += 32) {
    const int row = r + lane;
    const bool ok = row < b;
    const int k = ok ? (int)c[row] : 0x10000 + lane;
    const unsigned same = __match_any_sync(0xffffffffu, k);
    if (ok) {
      const int lower = __popc(same & ((1u << lane) - 1u));
      out[cnt[k][warp] + lower] = batch.hilbert[row];
    }
    __syncwarp();
    if (ok && lane == 31 - __clz(same)) cnt[k][warp] += __popc(same);
    __syncwarp();
  }
}

}  // namespace
