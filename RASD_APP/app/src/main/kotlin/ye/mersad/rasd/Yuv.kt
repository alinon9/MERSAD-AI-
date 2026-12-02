package ye.mersad.rasd

import androidx.camera.core.ImageProxy

/** Fast YUV_420_888 -> NV21 copy and 90/180/270 rotation (no Bitmap, so much cheaper than RGBA + createBitmap). */
object Yuv {
    fun toNv21(img: ImageProxy): ByteArray {
        val w = img.width; val h = img.height
        val out = ByteArray(w * h * 3 / 2)
        val yp = img.planes[0]; val up = img.planes[1]; val vp = img.planes[2]
        val yb = yp.buffer; val ub = up.buffer; val vb = vp.buffer
        for (r in 0 until h) { yb.position(r * yp.rowStride); yb.get(out, r * w, w) }
        var o = w * h
        val cw = w / 2; val ch = h / 2
        for (r in 0 until ch) {
            val ur = r * up.rowStride; val vr = r * vp.rowStride
            for (c in 0 until cw) {
                out[o++] = vb.get(vr + c * vp.pixelStride)
                out[o++] = ub.get(ur + c * up.pixelStride)
            }
        }
        return out
    }
}
