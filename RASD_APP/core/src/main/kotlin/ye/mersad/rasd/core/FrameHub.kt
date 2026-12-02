package ye.mersad.rasd.core

/** Holds the newest JPEG frame; stream clients block until a newer one arrives. */
class FrameHub {
    private val lock = Object()
    @Volatile var jpeg: ByteArray? = null
        private set
    @Volatile var seq: Long = 0
        private set
    @Volatile var width = 0
    @Volatile var height = 0
    @Volatile var framesTotal = 0L
        private set

    fun publish(data: ByteArray, w: Int = width, h: Int = height) {
        synchronized(lock) {
            jpeg = data; seq++; framesTotal++; width = w; height = h
            lock.notifyAll()
        }
    }

    /** Waits up to [timeoutMs] for a frame newer than [lastSeq]; returns null on timeout. */
    fun await(lastSeq: Long, timeoutMs: Long): Pair<Long, ByteArray>? {
        val end = System.currentTimeMillis() + timeoutMs
        synchronized(lock) {
            while (seq == lastSeq || jpeg == null) {
                val left = end - System.currentTimeMillis()
                if (left <= 0) return null
                lock.wait(left)
            }
            return Pair(seq, jpeg!!)
        }
    }
}
