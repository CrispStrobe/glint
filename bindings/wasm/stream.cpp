// MIT. Bounded interleaved CBR encoder for a single WASM worker.
// Push <= 32768 frames at a time. Copy data before the next call. For
// gapless MP3, prepend the Info frame returned by stream_tag after EOS.
#include "glint/glint.h"
#include "opus_ogg.hpp"
#include <algorithm>
#include <memory>
#include <vector>

int glint_cbr_header(glint_t, uint8_t*, int);
void glint_set_input_samples(glint_t, uint64_t);

namespace {
struct Stream {
    glint_t mp3 = nullptr;
    glint_aac_t aac = nullptr;
    glint_opus_enc_t opus = nullptr;
    glint::opus::OggOpusWriter ogg;
    int channels, block, used = 0;
    int64_t total = 0, emitted = 0;
    bool closed = false;
    float input[2304] = {};
    std::vector<uint8_t> bytes;
    ~Stream() {
        if (mp3) glint_destroy(mp3);
        if (aac) glint_aac_destroy(aac);
        if (opus) glint_opus_enc_destroy(opus);
    }
    bool frame() {
        std::fill(input + used * channels, input + block * channels, 0.f);
        if (opus) {
            uint8_t packet[1276];
            int n = glint_opus_encode(opus, input, block, packet, sizeof packet);
            if (n <= 0) return false;
            ogg.add_packet(packet, n, block);
        } else {
            float planar[2][1152];
            const float* ptr[] = {planar[0], planar[1]};
            for (int i = 0; i < block; i++)
                for (int c = 0; c < channels; c++)
                    planar[c][i] = input[i * channels + c];
            int n = 0;
            auto p = mp3 ? glint_encode_float(mp3, ptr, &n)
                         : glint_aac_encode_float(aac, ptr, &n);
            if (n < 0 || (!p && n)) return false;
            if (n) bytes.insert(bytes.end(), p, p + n);
        }
        used = 0;
        emitted += block;
        return true;
    }
};
}

extern "C" {
Stream* stream_open(int format, int rate, int channels, int kbps) {
    if (channels < 1 || channels > 2 || kbps <= 0 || kbps > 1024) return nullptr;
    auto s = std::make_unique<Stream>();
    s->channels = channels;
    if (format == GLINT_ENC_MP3) {
        glint_config cfg{};
        cfg.sample_rate = rate;
        cfg.num_channels = channels;
        cfg.mode = channels == 1 ? GLINT_MONO : GLINT_JOINT;
        cfg.bitrate = kbps;
        cfg.quality = GLINT_QUALITY_NORMAL;
        s->mp3 = glint_create(&cfg);
        if (!s->mp3) return nullptr;
        s->block = glint_samples_per_frame(s->mp3);
    } else if (format == GLINT_ENC_AAC) {
        glint_aac_config cfg{};
        cfg.sample_rate = rate;
        cfg.num_channels = channels;
        cfg.bitrate = kbps;
        cfg.quality = GLINT_QUALITY_NORMAL;
        s->aac = glint_aac_create(&cfg);
        if (!s->aac) return nullptr;
        s->block = glint_aac_samples_per_frame(s->aac);
    } else if (format == GLINT_ENC_OPUS && rate == 48000) {
        s->opus = glint_opus_enc_create(channels, kbps * 1000, 0);
        if (!s->opus) return nullptr;
        s->block = 960;
        s->ogg.begin(channels, 120, rate);
    } else return nullptr;
    if (s->block < 1 || s->block > 1152) return nullptr;
    return s.release();
}

int stream_push(Stream* s, const float* pcm, int frames, int last) {
    if (!s || s->closed || !pcm || frames <= 0 || frames > 32768) return -1;
    s->bytes.clear();
    s->total += frames;
    while (frames) {
        int n = std::min(frames, s->block - s->used);
        std::copy_n(pcm, n * s->channels, s->input + s->used * s->channels);
        pcm += n * s->channels;
        frames -= n;
        s->used += n;
        if (s->used == s->block && !s->frame()) return -1;
    }
    if (last) {
        s->closed = true;
        int delay = s->mp3 ? 1633 : s->opus ? 120 : 0;
        while (s->emitted < s->total + delay)
            if (!s->frame()) return -1;
        if (s->opus) s->bytes = s->ogg.finish(s->total);
        else {
            if (s->mp3) glint_set_input_samples(s->mp3, s->total);
            int n = 0;
            auto p = s->mp3 ? glint_flush(s->mp3, &n) : glint_aac_flush(s->aac, &n);
            if (n < 0 || (!p && n)) return -1;
            if (n) s->bytes.insert(s->bytes.end(), p, p + n);
        }
    } else if (s->opus) s->bytes = s->ogg.drain();
    return static_cast<int>(s->bytes.size());
}
int stream_tag(Stream* s) {
    if (!s || !s->closed || !s->mp3) return 0;
    s->bytes.resize(2048);
    return glint_cbr_header(s->mp3, s->bytes.data(), 2048);
}
const uint8_t* stream_data(Stream* s) { return s->bytes.data(); }
void stream_close(Stream* s) { delete s; }
}
