package ye.mersad.rasd.core

import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.SocketTimeoutException
import java.net.URL

data class MersadHost(val host: String, val port: Int, val name: String)
data class PairResult(val ok: Boolean, val message: String, val cam: String = "")

/** Client side of the «ربط مرصاد» flow. Plain JDK so it can be tested without a phone. */
object MersadLink {
    const val DISCOVERY_PORT = 47800
    private const val QUERY = "RASD_DISCOVER_MERSAD?"

    /** Broadcasts a UDP query and collects MERSAD instances that answer. */
    fun discover(timeoutMs: Int = 2000, broadcast: List<String> = listOf("255.255.255.255"), udpPort: Int = DISCOVERY_PORT): List<MersadHost> {
        val found = LinkedHashMap<String, MersadHost>()
        DatagramSocket().use { s ->
            s.broadcast = true
            s.soTimeout = 400
            val q = QUERY.toByteArray()
            val end = System.currentTimeMillis() + timeoutMs
            var sent = false
            while (System.currentTimeMillis() < end) {
                if (!sent || found.isEmpty()) {
                    for (b in broadcast) try { s.send(DatagramPacket(q, q.size, InetAddress.getByName(b), udpPort)) } catch (_: Exception) {}
                    sent = true
                }
                try {
                    val buf = ByteArray(512)
                    val p = DatagramPacket(buf, buf.size)
                    s.receive(p)
                    val txt = String(p.data, 0, p.length)
                    if (jsonStr(txt, "app") == "mersad") {
                        val port = jsonInt(txt, "port") ?: continue
                        val h = p.address.hostAddress ?: continue
                        found["$h:$port"] = MersadHost(h, port, jsonStr(txt, "name") ?: "MERSAD")
                    }
                } catch (_: SocketTimeoutException) {}
            }
        }
        return found.values.toList()
    }

    fun parseAddress(input: String): Pair<String, Int>? {
        val t = input.trim().removePrefix("http://").substringBefore('/')
        if (t.isEmpty()) return null
        val host = t.substringBefore(':')
        val port = if (t.contains(':')) t.substringAfter(':').toIntOrNull() ?: return null else 8000
        if (host.isBlank() || port !in 1..65535) return null
        return host to port
    }

    fun hello(host: String, port: Int): Boolean = try {
        val c = URL("http://$host:$port/api/rasd/hello").openConnection() as HttpURLConnection
        c.connectTimeout = 3000; c.readTimeout = 3000
        c.inputStream.bufferedReader().readText().contains("\"mersad\"")
    } catch (_: Exception) { false }

    fun pair(host: String, port: Int, code: String, name: String, streamPort: Int, token: String, rtspPort: Int = 0): PairResult {
        val body = """{"code":"${esc(code)}","name":"${esc(name)}","port":$streamPort,"token":"${esc(token)}"${if (rtspPort > 0) ",\"rtsp_port\":$rtspPort" else ""}}"""
        return try {
            val c = URL("http://$host:$port/api/rasd/pair").openConnection() as HttpURLConnection
            c.requestMethod = "POST"; c.doOutput = true
            c.connectTimeout = 4000; c.readTimeout = 12000          // MERSAD probes the phone stream before it answers
            c.setRequestProperty("Content-Type", "application/json")
            c.outputStream.use { it.write(body.toByteArray()) }
            val stream = if (c.responseCode in 200..299) c.inputStream else (c.errorStream ?: c.inputStream)
            val txt = stream.bufferedReader().readText()
            val ok = txt.contains("\"ok\": true") || txt.contains("\"ok\":true")
            PairResult(ok, jsonStr(txt, if (ok) "message" else "error") ?: if (ok) "تم الربط" else "فشل الربط", jsonStr(txt, "cam") ?: "")
        } catch (e: Exception) {
            PairResult(false, "تعذّر الاتصال بمرصاد. تأكد من العنوان وأن الجوال والكمبيوتر على نفس الشبكة.")
        }
    }

    internal fun esc(s: String) = s.replace("\\", "\\\\").replace("\"", "\\\"").replace("\n", " ")
    internal fun jsonStr(j: String, k: String): String? =
        Regex("\"" + Regex.escape(k) + "\"\\s*:\\s*\"((?:[^\"\\\\]|\\\\.)*)\"").find(j)?.groupValues?.get(1)?.let(::unesc)
    internal fun jsonInt(j: String, k: String): Int? =
        Regex("\"" + Regex.escape(k) + "\"\\s*:\\s*(\\d+)").find(j)?.groupValues?.get(1)?.toIntOrNull()
    private fun unesc(s: String): String {
        // Python json.dumps(ensure_ascii=False) keeps Arabic as is; handle \" \\ \n and \uXXXX anyway.
        val sb = StringBuilder(); var i = 0
        while (i < s.length) {
            val c = s[i]
            if (c == '\\' && i + 1 < s.length) {
                when (val n = s[i + 1]) {
                    'u' -> if (i + 5 < s.length + 0 && i + 6 <= s.length) { sb.append(s.substring(i + 2, i + 6).toInt(16).toChar()); i += 6; continue }
                    'n' -> { sb.append('\n'); i += 2; continue }
                    else -> { sb.append(n); i += 2; continue }
                }
            }
            sb.append(c); i++
        }
        return sb.toString()
    }
}
