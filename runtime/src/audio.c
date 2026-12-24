/* audio.c - productor C del ring PCM que consume el DMA HDMI. */
#include <audio.h>
#include <mmio.h>

static uint32_t audio_log2_frames(uint32_t frames) {
    uint32_t log2 = 0;
    if (frames < 16) return 0;
    while ((frames & 1u) == 0) {
        ++log2;
        frames >>= 1;
    }
    return frames == 1 ? log2 : 0;
}

int audio_ring_init(audio_ring_t *ring, int16_t *samples, uint32_t frames) {
    uint32_t log2 = audio_log2_frames(frames);
    if (log2 < 4 || log2 > 20 || !(REG(SYSTEM_DEVICES) & DEV_AUDIO)) return 0;
    /* El DMA lee el ring en rafagas de 16 bytes: con una base que no lo sea no recibe nunca la primera
     * lectura, el cursor de lectura se queda en 0 y al parar el consumidor se atasca el camino a la SDRAM. */
    if (((uint32_t)samples & 15u) != 0u) return 0;
    ring->samples = samples;
    ring->frames = frames;
    ring->read_index = 0;
    ring->write_index = 0;
    /* Desactivar reinicia READ_CURSOR. Configuramos base y tamaño antes de
     * publicar muestras; el llamador activa el consumidor con start() solo
     * cuando ya ha creado un colchón PCM real. */
    REG(AUDIO_CTRL) = 0;
    REG(AUDIO_RING_BASE) = (uint32_t)samples;
    REG(AUDIO_RING_LOG2) = log2;
    REG(AUDIO_WRITE_CURSOR) = 0;
    return 1;
}

void audio_ring_start(audio_ring_t *ring) {
    (void)ring;
    REG(AUDIO_CTRL) = MMIO_AUDIO_CTRL_ENABLE | MMIO_AUDIO_CTRL_CLEAR_STATS;
}

uint32_t audio_ring_available(audio_ring_t *ring) {
    uint32_t read_index = REG(AUDIO_READ_CURSOR);
    uint32_t write_index = ring->write_index;
    uint32_t available = write_index - read_index;
    ring->read_index = read_index;
    return available <= ring->frames ? available : 0;
}

uint32_t audio_ring_free(audio_ring_t *ring) {
    if (ring->frames < 2) return 0;
    return ring->frames - audio_ring_available(ring) - 1;
}

uint32_t audio_ring_write(audio_ring_t *ring, const int16_t *frames, uint32_t count) {
    uint32_t cursor;
    uint32_t copied;
    uint32_t free_frames = audio_ring_free(ring);

    if (count > free_frames) count = free_frames;
    cursor = ring->write_index;
    for (copied = 0; copied < count; copied++) {
        uint32_t index = cursor & (ring->frames - 1);
        ring->samples[index * AUDIO_CHANNELS] = frames[copied * AUDIO_CHANNELS];
        ring->samples[index * AUDIO_CHANNELS + 1] = frames[copied * AUDIO_CHANNELS + 1];
        cursor++;
    }
    /* Publicar después de todas las stores: el DMA puede leer ese frame en
     * cuanto vea el cursor, no antes. */
    ring->write_index = cursor;
    REG(AUDIO_WRITE_CURSOR) = cursor;
    return count;
}
