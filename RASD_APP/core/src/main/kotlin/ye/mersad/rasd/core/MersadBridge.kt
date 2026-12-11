package ye.mersad.rasd.core

import java.net.HttpURLConnection
import java.net.URL
import java.net.URLEncoder

/** One alert in the Murssad format (schema mersad.alert.v1), only the fields the phone shows. */
data class BridgeAlert(
    val id: Long,
    val alertType: String,
    val plate: String?,
    val plateConfidence: Double?,
    val readConfirmed: Boolean?,
    val timeIso: String?,
    val camera: String?,
    val detail: String?,
)

/**
 * Phone side of the Murssad bridge. The contract is in RASD_APP/contract/MURSSAD_BRIDGE_SPEC_AR.md.
 *  - Sends the newest JPEG frame about once a second to POST /api/mobile/frame.
 *  - Polls GET /api/mobile/alerts?since=N and hands each new mersad.alert.v1 alert to onAlert.
 * Every request carries the token in the X-Mersad-Token header, never in the URL.
 * Plain JVM (no Android classes), so it can be compiled and tested without the Android SDK.
 */
class MersadBridge(
    private val hub: FrameHub,
    private val host: String,
    private val port: Int,
    private val token: String,
    private val camera: () -> String,
    private val initialSince: Long,
    private val onCursor: (Long) -> Unit,
    private val onAlert: (BridgeAlert) -> Unit,
    private val onStatus: (String) -> Unit,
    private val frameIntervalMs: Long = 1000L,
    private val alertPollMs: Long = 2000L,
) {
    @Volatile private var running = false
    private var frameThread: Thread? = null
    private var alertThread: Thread? = null

    fun start() {
        if (running) return
        running = true
        val ft = Thread({ frameLoop() }, "rasd-bridge-frames")
        ft.isDaemon = true
        ft.start()
        frameThread = ft
        val at = Thread({ alertLoop() }, "rasd-bridge-alerts")
        at.isDaemon = true
        at.start()
        alertThread = at
    }

    fun stop() {
        running = false
        frameThread?.interrupt()
        alertThread?.interrupt()
    }

    private fun base() = "http://$host:$port"

    private fun frameLoop() {
        var last = -1L
        var lastSent = 0L
        var fails = 0
        while (running) {
            val f = hub.await(last, 2000L) ?: continue
            last = f.first
            val now = System.currentTimeMillis()
            if (now - lastSent < frameIntervalMs) continue
            lastSent = now
            val code = try { postFrame(f.second, f.first) } catch (_: Exception) { -1 }
            if (code in 200..299) {
                if (fails > 0) onStatus("متصل بمرصاد")
                fails = 0
            } else {
                fails++
                onStatus("تعذّر إرسال الصورة إلى مرصاد، نعيد المحاولة")
                // back off 2, 4, 8, 16 s (max); frames are skipped meanwhile, the stream itself keeps running
                try { Thread.sleep(2000L shl minOf(fails, 3)) } catch (_: InterruptedException) {}
            }
        }
    }

    private fun postFrame(jpeg: ByteArray, seq: Long): Int {
        val url = URL("${base()}/api/mobile/frame?camera=${enc(camera())}&seq=$seq&t=${System.currentTimeMillis()}")
        val c = url.openConnection() as HttpURLConnection
        try {
            c.requestMethod = "POST"
            c.doOutput = true
            c.connectTimeout = 3000
            c.readTimeout = 6000
            c.setRequestProperty("Content-Type", "image/jpeg")
            c.setRequestProperty("X-Mersad-Token", token)
            c.setFixedLengthStreamingMode(jpeg.size)
            c.outputStream.use { it.write(jpeg) }
            val code = c.responseCode
            try { (if (code in 200..299) c.inputStream else c.errorStream)?.close() } catch (_: Exception) {}
            return code
        } finally {
            c.disconnect()
        }
    }

    private fun alertLoop() {
        // initialSince < 0 means "never linked yet": start at the newest alert, so old alerts are not announced again
        var since = initialSince
        while (running) {
            try {
                val limit = if (since < 0) 1 else 50
                val (code, body) = get("/api/mobile/alerts?since=${maxOf(since, 0L)}&limit=$limit")
                if (code in 200..299) {
                    val root = Json.parse(body) as? Map<*, *>
                    if (root != null && root["ok"] == true) {
                        val maxId = num(root["max_id"])?.toLong()
                        if (since < 0) {
                            if (maxId != null) since = maxId
                        } else {
                            val items = root["alerts"] as? List<*> ?: emptyList<Any?>()
                            for (item in items) {
                                val a = parseAlert(item as? Map<*, *> ?: continue) ?: continue
                                if (a.id <= since) continue
                                onAlert(a)
                                since = maxOf(since, a.id)
                            }
                            // server numbering went back (database reset): follow the server's newest id
                            if (maxId != null && maxId < since) since = maxId
                        }
                        onCursor(since)
                        onStatus("متصل بمرصاد")
                    }
                } else {
                    onStatus("مرصاد رفض الطلب (تحقق من الرمز)")
                }
            } catch (_: Exception) {
                onStatus("تعذّر الوصول إلى مرصاد")
            }
            try { Thread.sleep(alertPollMs) } catch (_: InterruptedException) {}
        }
    }

    private fun get(path: String): Pair<Int, String> {
        val c = URL(base() + path).openConnection() as HttpURLConnection
        try {
            c.requestMethod = "GET"
            c.connectTimeout = 3000
            c.readTimeout = 6000
            c.setRequestProperty("X-Mersad-Token", token)
            val code = c.responseCode
            val stream = if (code in 200..299) c.inputStream else c.errorStream
            val body = stream?.bufferedReader()?.use { it.readText() } ?: ""
            require(body.length <= 2_000_000) { "reply too large" }
            return code to body
        } finally {
            c.disconnect()
        }
    }

    companion object {
        const val ALERT_SCHEMA = "mersad.alert.v1"

        /** Returns the alert, or null when the object is not a mersad.alert.v1 alert. */
        fun parseAlert(m: Map<*, *>): BridgeAlert? {
            if (m["schema"] != ALERT_SCHEMA) return null
            val id = num(m["alert_id"])?.toLong() ?: return null
            return BridgeAlert(
                id = id,
                alertType = m["alert_type"]?.toString() ?: "",
                plate = m["plate"]?.toString(),
                plateConfidence = num(m["plate_confidence"]),
                readConfirmed = m["read_confirmed"] as? Boolean,
                timeIso = m["time_iso"]?.toString(),
                camera = m["camera"]?.toString(),
                detail = m["detail"]?.toString(),
            )
        }

        private fun num(v: Any?): Double? = (v as? Number)?.toDouble()

        private fun enc(s: String): String = URLEncoder.encode(s, "UTF-8").replace("+", "%20")
    }
}
