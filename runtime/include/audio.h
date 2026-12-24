/* audio.h - ring PCM compartido entre el productor y el dispositivo de audio.
 *
 * El formato inicial de MiniGPU es siempre PCM firmado S16, estéreo
 * intercalado, a 48 kHz: { L0, R0, L1, R1, ... }. Los cursores son absolutos:
 * el índice físico se obtiene con `cursor & (frames - 1)`. El DMA HDMI lee el
 * cursor y el productor publica frames completos avanzando `write_index`.
 */
#ifndef MINI_AUDIO_H
#define MINI_AUDIO_H

#include <stdint.h>

#define AUDIO_SAMPLE_RATE 48000u
#define AUDIO_CHANNELS 2u
#define AUDIO_BYTES_PER_FRAME 4u

typedef struct {
    int16_t *samples;
    uint32_t frames;
    uint32_t read_index;
    uint32_t write_index;
} audio_ring_t;

/* Configura el ring del DMA AUDIO, pero deja el consumidor parado. `frames` ha
 * de ser potencia de dos entre 16 y 1.048.576, y `samples` ha de estar alineado a
 * 16 bytes (si no, devuelve 0: con otra alineacion el DMA no llega a leer);
 * devuelve 1 si es válido y hay DEV_AUDIO. El productor debe publicar una precarga y llamar a start(). */
int audio_ring_init(audio_ring_t *ring, int16_t *samples, uint32_t frames);
void audio_ring_start(audio_ring_t *ring);
uint32_t audio_ring_available(audio_ring_t *ring);
uint32_t audio_ring_free(audio_ring_t *ring);
uint32_t audio_ring_write(audio_ring_t *ring, const int16_t *frames, uint32_t count);

#endif
