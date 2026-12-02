package ye.mersad.rasd.core

/** NV21 rotation (90/180/270), pure JVM so it is unit-tested. */
object Nv21 {
    fun rotate(src: ByteArray, w: Int, h: Int, deg: Int): ByteArray {
        val dst = ByteArray(src.size)
        val cw = w / 2; val ch = h / 2; val base = w * h
        when (deg) {
            90 -> {
                for (y in 0 until h) { val so = y * w; val dc = h - 1 - y; for (x in 0 until w) dst[x * h + dc] = src[so + x] }
                for (y in 0 until ch) for (x in 0 until cw) {
                    val s = base + (y * cw + x) * 2; val d = base + (x * ch + (ch - 1 - y)) * 2
                    dst[d] = src[s]; dst[d + 1] = src[s + 1]
                }
            }
            270 -> {
                for (y in 0 until h) { val so = y * w; for (x in 0 until w) dst[(w - 1 - x) * h + y] = src[so + x] }
                for (y in 0 until ch) for (x in 0 until cw) {
                    val s = base + (y * cw + x) * 2; val d = base + ((cw - 1 - x) * ch + y) * 2
                    dst[d] = src[s]; dst[d + 1] = src[s + 1]
                }
            }
            180 -> {
                for (i in 0 until base) dst[base - 1 - i] = src[i]
                val n = cw * ch
                for (i in 0 until n) { val s = base + i * 2; val d = base + (n - 1 - i) * 2; dst[d] = src[s]; dst[d + 1] = src[s + 1] }
            }
            else -> return src
        }
        return dst
    }
}
