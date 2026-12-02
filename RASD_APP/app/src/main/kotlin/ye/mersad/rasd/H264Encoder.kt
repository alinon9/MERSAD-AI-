package ye.mersad.rasd

import android.media.MediaCodec
import android.media.MediaCodecInfo
import android.media.MediaFormat
import android.os.Build
import ye.mersad.rasd.core.H264
import ye.mersad.rasd.core.RtspServer

/** Hardware H.264 encoder (MediaCodec). Takes NV21 frames, hands Annex-B access units to the RTSP server. */
class H264Encoder(private val rtsp: RtspServer) {
    private var codec: MediaCodec? = null
    private var drain: Thread? = null
    @Volatile private var running = false
    var width = 0; private set
    var height = 0; private set
    @Volatile var lastError: String? = null

    private fun bitrate(w: Int, h: Int, fps: Int, bpp: Double) = (w.toDouble() * h * fps * bpp).toLong().coerceIn(1_500_000L, 40_000_000L).toInt()

    @Synchronized fun ensure(w: Int, h: Int, fps: Int, bpp: Double): Boolean {
        if (codec != null && w == width && h == height) return true
        release()
        val w2 = w and 1.inv(); val h2 = h and 1.inv()
        // try High profile first, then whatever the device accepts
        for (profile in intArrayOf(MediaCodecInfo.CodecProfileLevel.AVCProfileHigh, MediaCodecInfo.CodecProfileLevel.AVCProfileMain, 0)) {
            var c: MediaCodec? = null
            try {
                val f = MediaFormat.createVideoFormat(MediaFormat.MIMETYPE_VIDEO_AVC, w2, h2)
                f.setInteger(MediaFormat.KEY_COLOR_FORMAT, MediaCodecInfo.CodecCapabilities.COLOR_FormatYUV420Flexible)
                f.setInteger(MediaFormat.KEY_BIT_RATE, bitrate(w2, h2, fps, bpp))
                f.setInteger(MediaFormat.KEY_FRAME_RATE, fps)
                f.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, 1)
                f.setInteger(MediaFormat.KEY_BITRATE_MODE, MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR)
                if (profile != 0) f.setInteger(MediaFormat.KEY_PROFILE, profile)
                if (Build.VERSION.SDK_INT >= 23) f.setInteger(MediaFormat.KEY_PRIORITY, 0)
                if (Build.VERSION.SDK_INT >= 30) f.setInteger(MediaFormat.KEY_LATENCY, 1)
                c = MediaCodec.createEncoderByType(MediaFormat.MIMETYPE_VIDEO_AVC)
                c.configure(f, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE)
                c.start()
                codec = c; width = w2; height = h2; running = true; lastError = null
                drain = Thread { drainLoop(c) }.apply { isDaemon = true; name = "rasd-h264-drain"; start() }
                return true
            } catch (e: Exception) {
                lastError = e.message ?: "تعذّر تشغيل مشفّر H.264"
                try { c?.release() } catch (_: Exception) {}
            }
        }
        return false
    }

    /** [nv21] is w*h*3/2 bytes (V,U interleaved), already rotated. Drops the frame if the encoder is busy. */
    fun encode(nv21: ByteArray, w: Int, h: Int, ptsUs: Long) {
        val c = codec ?: return
        if (w != width && (w and 1.inv()) != width) return
        try {
            val idx = c.dequeueInputBuffer(0)
            if (idx < 0) return
            val img = c.getInputImage(idx)
            if (img == null) { c.queueInputBuffer(idx, 0, 0, ptsUs, 0); return }
            val ww = width; val hh = height
            val pl = img.planes
            val yb = pl[0].buffer; val ys = pl[0].rowStride
            for (r in 0 until hh) { yb.position(r * ys); yb.put(nv21, r * w, ww) }
            val ub = pl[1].buffer; val vb = pl[2].buffer
            val us = pl[1].rowStride; val vs = pl[2].rowStride; val up = pl[1].pixelStride; val vp = pl[2].pixelStride
            val base = w * h; val cw = w / 2
            for (r in 0 until hh / 2) {
                var s = base + r * cw * 2
                val uo = r * us; val vo = r * vs
                for (col in 0 until ww / 2) {
                    vb.put(vo + col * vp, nv21[s]); ub.put(uo + col * up, nv21[s + 1]); s += 2
                }
            }
            c.queueInputBuffer(idx, 0, ww * hh * 3 / 2, ptsUs, 0)
        } catch (e: Exception) { lastError = e.message }
    }

    private fun drainLoop(c: MediaCodec) {
        val info = MediaCodec.BufferInfo()
        while (running) {
            try {
                val i = c.dequeueOutputBuffer(info, 100_000)
                if (i < 0) continue
                val buf = c.getOutputBuffer(i)
                if (buf != null && info.size > 0) {
                    val data = ByteArray(info.size)
                    buf.position(info.offset); buf.get(data, 0, info.size)
                    if (info.flags and MediaCodec.BUFFER_FLAG_CODEC_CONFIG != 0) {
                        val nals = H264.splitNals(data)
                        val sps = nals.firstOrNull { H264.type(it) == 7 }; val pps = nals.firstOrNull { H264.type(it) == 8 }
                        if (sps != null && pps != null) rtsp.setParams(sps, pps)
                    } else {
                        val key = info.flags and MediaCodec.BUFFER_FLAG_KEY_FRAME != 0
                        if (key && !rtsp.hasParams()) {   // some devices put SPS/PPS inside the first IDR instead
                            val nals = H264.splitNals(data)
                            val sps = nals.firstOrNull { H264.type(it) == 7 }; val pps = nals.firstOrNull { H264.type(it) == 8 }
                            if (sps != null && pps != null) rtsp.setParams(sps, pps)
                        }
                        rtsp.feed(data, info.presentationTimeUs, key)
                    }
                }
                c.releaseOutputBuffer(i, false)
            } catch (e: IllegalStateException) { break } catch (e: Exception) { lastError = e.message }
        }
    }

    @Synchronized fun release() {
        running = false
        val c = codec; codec = null
        try { drain?.join(500) } catch (_: Exception) {}
        drain = null
        try { c?.stop() } catch (_: Exception) {}
        try { c?.release() } catch (_: Exception) {}
    }
}
