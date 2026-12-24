#pragma once

#include "tiles.cuh"

namespace {

struct Routing {
  float *qmean, *kmean, *anchor;
  bf16 *key, *value;
  float* bias;
  uint16_t* selected;
  uint32_t* mask;
  int words;

  Routing(Arena& arena, size_t heads, int tiles) {
    const size_t rows = heads * tiles;
    words = (tiles + 31) / 32;
    qmean = arena.take<float>(rows * D);
    kmean = arena.take<float>(rows * D);
    anchor = arena.take<float>(heads * D);
    key = arena.take<bf16>(rows * D);
    value = arena.take<bf16>(rows * D);
    bias = arena.take<float>(rows);
    selected = arena.take<uint16_t>(rows * tiles);
    mask = arena.take<uint32_t>(rows * words);
  }
};

__global__ void tile_means(Batch batch, Routing route) {
  const int tile = blockIdx.x, head = blockIdx.y, d = threadIdx.x;
  const int start = tile * Tile, end = min(start + Tile, batch.sparse);
  const bf16* q = batch.plane(head, 0) + d;
  const bf16* k = batch.plane(head, 1) + d;
  float sq = 0.f, sk = 0.f;
  for (int r = start; r < end; ++r) {
    sq += ld_bf(q + r * D);
    sk += ld_bf(k + r * D);
  }
  const float inv = 1.f / (end - start);
  route.qmean[(head * batch.tiles + tile) * D + d] = sq * inv;
  // Transpose to keep neighboring tile scores contiguous in the routing kernel.
  route.kmean[(head * D + d) * batch.tiles + tile] = sk * inv;
}

// The final tile may have fewer than 64 rows. Weight its mean accordingly.
__global__ void head_anchor(Batch batch, Routing route) {
  const int head = blockIdx.x, d = threadIdx.x;
  float sum = 0.f;
  for (int t = 0; t < batch.tiles; ++t) {
    const int n = min(Tile, batch.sparse - t * Tile);
    sum += route.qmean[(head * batch.tiles + t) * D + d] * n;
  }
  route.anchor[head * D + d] = sum / batch.sparse;
}

// Represent each tile by the softmax-weighted K and V under the head's mean
// query a. The bias preserves logsumexp(a K^T / sqrt(D)) at the rounded key.
__global__ void summarize(Batch batch, Routing route) {
  __shared__ float part[Tile][4], prob[Tile], sm[8];
  const int tile = blockIdx.x, head = blockIdx.y, tid = threadIdx.x;
  const int start = tile * Tile, n = min(Tile, batch.sparse - start);
  const bf16* k = batch.plane(head, 1) + start * D;
  const bf16* v = batch.plane(head, 2) + start * D;
  const float* a = route.anchor + head * D;
  const int row = tid >> 2, section = tid & 3;
  float dot = 0.f;
  if (row < n) {
#pragma unroll
    for (int i = 0; i < 32; ++i) {
      const int d = section * 32 + i;
      dot += a[d] * ld_bf(k + row * D + d);
    }
  }
  part[row][section] = dot;
  __syncthreads();
  float logit = -INFINITY;
  if (tid < n) logit = (part[tid][0] + part[tid][1] + part[tid][2] + part[tid][3]) * Scale;
  float mx = logit;
#pragma unroll
  for (int o = 16; o > 0; o >>= 1) mx = fmaxf(mx, __shfl_xor_sync(0xffffffffu, mx, o));
  if ((tid & 31) == 0) sm[tid >> 5] = mx;
  __syncthreads();
  mx = fmaxf(sm[0], sm[1]);
  const float e = tid < n ? expf(logit - mx) : 0.f;
  const float sum = block_reduce_sum<256>(e, sm);
  if (tid < n) prob[tid] = e / sum;
  __syncthreads();

  const int d = tid % D;
  const bf16* src = tid < D ? k : v;
  float acc = 0.f;
  for (int r = 0; r < n; ++r) acc += prob[r] * ld_bf(src + r * D + d);
  const int at = head * batch.tiles + tile;
  const bf16 w = __float2bfloat16_rn(acc);
  (tid < D ? route.key : route.value)[at * D + d] = w;
  const float ad = tid < D ? a[d] * __bfloat162float(w) : 0.f;
  const float ak = block_reduce_sum<256>(ad, sm);
  if (tid == 0) route.bias[at] = (mx + logf(sum)) / Scale - ak;
}

// Top-k by mean(Q) dot mean(K), breaking ties by lower tile index. Emit an
// ascending list for exact attention and a mask to suppress its summaries.
__global__ void select_tiles(Batch batch, Routing route) {
  __shared__ float q[D];
  __shared__ int key[MaxTiles], cnt[8];
  __shared__ uint32_t bits[MaxTiles / 32];
  const int head = blockIdx.y, tid = threadIdx.x;
  const int nt = batch.tiles, words = route.words;
  const int row = head * nt + blockIdx.x;
  const int k = batch.topk[head];
  if (tid < D) q[tid] = route.qmean[row * D + tid];
  if (tid < words) bits[tid] = 0u;
  __syncthreads();
  for (int t = tid; t < nt; t += 256) {
    float s = 0.f;
#pragma unroll 8
    for (int d = 0; d < D; ++d) s += q[d] * route.kmean[(head * D + d) * nt + t];
    // order-preserving float -> signed int
    int b = __float_as_int(s + 0.0f);
    key[t] = b >= 0 ? b : (int)(0x80000000u - (uint32_t)b);
  }
  __syncthreads();
  auto count_ge = [&](int thr) {
    int c = 0;
    for (int t = tid; t < nt; t += 256) c += key[t] >= thr;
#pragma unroll
    for (int o = 16; o > 0; o >>= 1) c += __shfl_xor_sync(0xffffffffu, c, o);
    __syncthreads();
    if ((tid & 31) == 0) cnt[tid >> 5] = c;
    __syncthreads();
    int r = 0;
#pragma unroll
    for (int w = 0; w < 8; ++w) r += cnt[w];
    return r;
  };
  // largest thr with count(key >= thr) >= k
  int64_t lo = INT32_MIN, hi = INT32_MAX;
  while (lo < hi) {
    const int64_t mid = (lo + hi + 1) >> 1;
    if (count_ge((int)mid) >= k) lo = mid;
    else hi = mid - 1;
  }
  const int thr = (int)lo;
  const int above = thr == 2147483647 ? 0 : count_ge(thr + 1);
  int ties = k - above;  // how many keys == thr to keep (lowest ids first)
  // rank of a tie = number of equal keys with a smaller id; nt is small, count directly
  for (int t = tid; t < nt; t += 256) {
    bool sel = key[t] > thr;
    if (key[t] == thr) {
      int before = 0;
      for (int u = 0; u < t && before < ties; ++u) before += key[u] == thr;
      sel = before < ties;
    }
    if (sel) atomicOr(&bits[t >> 5], 1u << (t & 31));
  }
  __syncthreads();
  uint16_t* out = route.selected + row * nt;
  for (int t = tid; t < nt; t += 256) {
    const int w = t >> 5;
    if ((bits[w] >> (t & 31)) & 1u) {
      int pos = __popc(bits[w] & ((1u << (t & 31)) - 1u));
      for (int i = 0; i < w; ++i) pos += __popc(bits[i]);
      out[pos] = t;
    }
  }
  if (tid < words) route.mask[row * words + tid] = bits[tid];
}

}  // namespace
