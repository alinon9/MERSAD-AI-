package ye.mersad.rasd.core

import java.io.File
import java.net.HttpURLConnection
import java.net.URL
import java.util.Base64

/** JVM harness: serves a generated MJPEG stream through the real RasdServer and pairs with a real MERSAD.
 *  usage: SelfTest serve <port> <token> <jpgDir>   |  SelfTest pair <host> <port> <code> <streamPort> <token> */
fun main(args: Array<String>) {
    when (args.getOrNull(0)) {
        "serve" -> {
            val hub = FrameHub()
            val dir = File(args[3]); val frames = dir.listFiles { f -> f.name.endsWith(".jpg") }!!.sortedBy { it.name }.map { it.readBytes() }
            val token = args[2]
            val srv = RasdServer(hub, { token }, { """{"app":"rasd"}""" })
            val p = srv.start(args[1].toInt())
            println("RASD_SERVING $p")
            var i = 0
            while (true) { hub.publish(frames[i++ % frames.size], 640, 480); Thread.sleep(66) }
        }
        "pair" -> {
            val r = MersadLink.pair(args[1], args[2].toInt(), args[3], "اختبار", args[4].toInt(), args[5])
            println("PAIR ${r.ok} ${r.message} ${r.cam}")
            System.exit(if (r.ok) 0 else 1)
        }
        "discover" -> { println(MersadLink.discover(3000, listOf("127.0.0.1"), args.getOrNull(1)?.toInt() ?: MersadLink.DISCOVERY_PORT)) }
        "unit" -> unit()
        else -> println("usage")
    }
}

private fun check(n: String, ok: Boolean) { println((if (ok) "PASS " else "FAIL ") + n); if (!ok) System.exit(1) }

private fun unit() {
    val hub = FrameHub(); val tok = Token.generate()
    check("token is 24 chars", tok.length == 24)
    val srv = RasdServer(hub, { tok }); val port = srv.start(0)
    fun get(path: String, auth: String? = null): Pair<Int, ByteArray> {
        val c = URL("http://127.0.0.1:$port$path").openConnection() as HttpURLConnection
        if (auth != null) c.setRequestProperty("Authorization", auth)
        return try { c.responseCode to c.inputStream.readBytes() } catch (e: Exception) { c.responseCode to ByteArray(0) }
    }
    check("no token -> 401", get("/snapshot").first == 401)
    check("wrong token -> 401", get("/snapshot?t=nope").first == 401)
    check("no frame yet -> 503", get("/snapshot?t=$tok").first == 503)
    hub.publish(byteArrayOf(0xFF.toByte(), 0xD8.toByte(), 1, 2, 3), 10, 10)
    check("snapshot with ?t= -> 200 JPEG", get("/snapshot?t=$tok").let { it.first == 200 && it.second[0] == 0xFF.toByte() })
    val basic = "Basic " + Base64.getEncoder().encodeToString("rasd:$tok".toByteArray())
    check("snapshot with Basic auth -> 200", get("/snapshot", basic).first == 200)
    check("unknown path -> 404", get("/x?t=$tok").first == 404)
    check("parseAddress ip:port", MersadLink.parseAddress("http://192.168.1.5:8000/") == ("192.168.1.5" to 8000))
    check("parseAddress default port", MersadLink.parseAddress("192.168.1.5") == ("192.168.1.5" to 8000))
    check("parseAddress rejects junk", MersadLink.parseAddress("a:b") == null)
    check("json arabic", MersadLink.jsonStr("""{"ok": false, "error": "رمز خاطئ"}""", "error") == "رمز خاطئ")
    check("json unicode escape", MersadLink.jsonStr("{\"error\": \"\\u0631\"}", "error") == "ر")
    srv.stop()
    println("UNIT OK")
}
