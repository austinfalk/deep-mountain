// MLX affine quantization for the two pinned packs. Each group of 64 BF16
// values produces 64 bytes (16 little-endian U32s) and one BF16 scale and bias.
#include <math.h>
#include <stdint.h>
#include <string.h>

static uint16_t bf16(float value) {
    uint32_t bits;
    memcpy(&bits, &value, sizeof bits);
    return (bits + 0x7fff + ((bits >> 16) & 1)) >> 16;  // nearest even
}

int quantize(const uint16_t *src, size_t groups, uint8_t *weights,
             uint16_t *scales, uint16_t *biases) {
    for (size_t g = 0; g < groups; g++) {
        float x[64], low = INFINITY, high = -INFINITY;
        for (int i = 0; i < 64; i++) {
            uint32_t bits = (uint32_t)*src++ << 16;
            memcpy(&x[i], &bits, sizeof bits);
            if (!isfinite(x[i])) return -1;
            low = fminf(low, x[i]);
            high = fmaxf(high, x[i]);
        }
        // Anchor the larger magnitude endpoint and make zero representable.
        // Integer ties round away from zero, unlike the BF16 conversions.
        float scale = fmaxf((high - low) / 255.0f, 1e-7f);
        float edge = low;
        if (fabsf(low) <= fabsf(high)) {
            scale = -scale;
            edge = high;
        }
        float zero = roundf(edge / scale);
        float bias = zero == 0 ? 0 : edge;
        if (zero != 0) scale = edge / zero;
        if (!isfinite(scale) || scale == 0) return -1;
        scales[g] = bf16(scale);
        biases[g] = bf16(bias);
        for (int i = 0; i < 64; i++) {
            float q = roundf((x[i] - bias) / scale);
            if (!(q >= 0)) return -1;
            *weights++ = (uint8_t)fminf(q, 255.0f);
        }
    }
    return 0;
}
