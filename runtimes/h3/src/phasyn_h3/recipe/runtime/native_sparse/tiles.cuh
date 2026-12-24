#pragma once

#include <cuda_bf16.h>
#include <cuda_runtime.h>
#include <stdint.h>
#include <string.h>

namespace {

using bf16 = __nv_bfloat16;
constexpr int D = 128;
constexpr int Tile = 64;
constexpr int TileBytes = Tile * D * sizeof(bf16);
constexpr int MaxTiles = 4096;
constexpr float Scale = 0.08838834764831844f;  // 1 / sqrt(D)
constexpr float ScaleLog2 = Scale * 1.4426950408889634f;

enum Order : int { Hilbert, Raster, Content };

// The caller owns one scratch buffer. The same layout pass sizes and partitions it.
struct Arena {
  uint8_t* base;
  size_t used = 0;

  template <typename T>
  T* take(size_t count) {
    const size_t offset = used;
    used += (count * sizeof(T) + 15) & ~size_t(15);
    return base ? reinterpret_cast<T*>(base + offset) : nullptr;
  }
};

// Pack the current batch of heads once into [head, Q/K/V, row, channel].
// The two permutations per content head map ordered Q and KV rows to raster.
struct Batch {
  int rows, sparse, tiles;
  const int *kind, *topk, *hilbert;
  bf16* data;
  int* maps;

  __device__ bf16* plane(int head, int side) const {
    return data + (head * 3 + side) * size_t(rows) * D;
  }

  __device__ int* order(int head, int side) const {
    return maps + (2 * head + side) * sparse;
  }
};

__device__ __forceinline__ float ld_bf(const bf16* p) { return __bfloat162float(*p); }

template <int NT>
__device__ __forceinline__ float block_reduce_sum(float v, float* sm) {
#pragma unroll
  for (int o = 16; o > 0; o >>= 1) v += __shfl_xor_sync(0xffffffffu, v, o);
  const int warp = threadIdx.x >> 5, lane = threadIdx.x & 31;
  __syncthreads();  // protect sm reuse across calls
  if (lane == 0) sm[warp] = v;
  __syncthreads();
  float r = 0.f;
#pragma unroll
  for (int w = 0; w < NT / 32; ++w) r += sm[w];
  return r;
}

__device__ __forceinline__ uint32_t smem_addr(const void* p) {
  return static_cast<uint32_t>(__cvta_generic_to_shared(p));
}
__device__ __forceinline__ void cp_async16(uint32_t dst, const void* src, bool pred) {
  const int sz = pred ? 16 : 0;
  asm volatile("cp.async.cg.shared.global [%0], [%1], 16, %2;\n" ::"r"(dst), "l"(src), "r"(sz));
}
__device__ __forceinline__ void cp_async_commit() { asm volatile("cp.async.commit_group;\n" ::); }
template <int N>
__device__ __forceinline__ void cp_async_wait() {
  asm volatile("cp.async.wait_group %0;\n" ::"n"(N));
}
__device__ __forceinline__ void ldsm_x4(uint32_t& r0, uint32_t& r1, uint32_t& r2, uint32_t& r3, uint32_t a) {
  asm volatile("ldmatrix.sync.aligned.m8n8.x4.shared.b16 {%0,%1,%2,%3}, [%4];\n"
               : "=r"(r0), "=r"(r1), "=r"(r2), "=r"(r3)
               : "r"(a));
}
__device__ __forceinline__ void ldsm_x4_t(uint32_t& r0, uint32_t& r1, uint32_t& r2, uint32_t& r3, uint32_t a) {
  asm volatile("ldmatrix.sync.aligned.m8n8.x4.trans.shared.b16 {%0,%1,%2,%3}, [%4];\n"
               : "=r"(r0), "=r"(r1), "=r"(r2), "=r"(r3)
               : "r"(a));
}
__device__ __forceinline__ void mma16816(float (&d)[4], uint32_t a0, uint32_t a1, uint32_t a2, uint32_t a3, uint32_t b0,
                                         uint32_t b1) {
  asm volatile(
      "mma.sync.aligned.m16n8k16.row.col.f32.bf16.bf16.f32 {%0,%1,%2,%3}, {%4,%5,%6,%7}, {%8,%9}, "
      "{%0,%1,%2,%3};\n"
      : "+f"(d[0]), "+f"(d[1]), "+f"(d[2]), "+f"(d[3])
      : "r"(a0), "r"(a1), "r"(a2), "r"(a3), "r"(b0), "r"(b1));
}
__device__ __forceinline__ uint32_t pack_bf16(float lo, float hi) {
  const __nv_bfloat162 v = __floats2bfloat162_rn(lo, hi);
  uint32_t packed;
  memcpy(&packed, &v, sizeof(packed));
  return packed;
}
__device__ __forceinline__ float fast_exp2(float x) {
  float y;
  asm("ex2.approx.ftz.f32 %0, %1;" : "=f"(y) : "f"(x));
  return y;
}
// byte offset of 16-byte chunk `ch` (0..15) of tile row `r` (rows of 256 bytes)
__device__ __forceinline__ uint32_t swz(int r, int ch) { return (uint32_t)(r * 256 + ((ch ^ (r & 7)) << 4)); }

// Four warps stage 64 rows in XOR-swizzled shared memory. Zero-fill the
// incomplete last tile without issuing loads outside the supplied tensor.
__device__ __forceinline__ void load_tile(uint32_t dst, const bf16* src, int start, int end) {
  const int ch = threadIdx.x & 15;
#pragma unroll
  for (int i = 0; i < 8; ++i) {
    const int row = (threadIdx.x >> 4) + i * 8;
    const int g = start + row;
    cp_async16(dst + swz(row, ch), src + size_t(g < end ? g : start) * D + ch * 8, g < end);
  }
}

// Reuse the same BF16 dot products for nearest-landmark assignment and QK^T.
struct Query {
  uint32_t f[8][4];

  __device__ __forceinline__ void read(uint32_t data) {
    const int lane = threadIdx.x & 31;
    const int row = (threadIdx.x >> 5) * 16 + (lane & 15);
#pragma unroll
    for (int i = 0; i < 8; ++i) {
      ldsm_x4(f[i][0], f[i][1], f[i][2], f[i][3], data + swz(row, i * 2 + (lane >> 4)));
    }
  }

  __device__ __forceinline__ void scores(uint32_t keys, float (&s)[8][4]) const {
    const int lane = threadIdx.x & 31;
#pragma unroll
    for (int i = 0; i < 8; ++i) {
#pragma unroll
      for (int j = 0; j < 8; j += 2) {
        uint32_t b0, b1, b2, b3;
        const int row = j * 8 + (lane & 7) + ((lane >> 4) << 3);
        const int ch = i * 2 + ((lane >> 3) & 1);
        ldsm_x4(b0, b1, b2, b3, keys + swz(row, ch));
        mma16816(s[j], f[i][0], f[i][1], f[i][2], f[i][3], b0, b1);
        mma16816(s[j + 1], f[i][0], f[i][1], f[i][2], f[i][3], b2, b3);
      }
    }
  }
};

}  // namespace
