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
        "rtsp-serve" -> {   // rtsp-serve <port> <token> <annexb.h264 with AUDs> : loops the file as a live stream
            val data = File(args[3]).readBytes()
            val srv = RtspServer({ args[2] })
            val p = srv.start(args[1].toInt())
            val nals = H264.splitNals(data)
            val spsN = nals.first { H264.type(it) == 7 }; val ppsN = nals.first { H264.type(it) == 8 }
            srv.setParams(spsN, ppsN)
            val aus = ArrayList<Pair<ByteArray, Boolean>>()
            var cur = ArrayList<ByteArray>()
            fun flush() { if (cur.isNotEmpty()) { val bo = java.io.ByteArrayOutputStream(); cur.forEach { bo.write(byteArrayOf(0, 0, 0, 1)); bo.write(it) }; aus.add(bo.toByteArray() to cur.any { H264.type(it) == 5 }); cur = ArrayList() } }
            for (n in nals) { if (H264.type(n) == 9) flush(); if (H264.type(n) != 7 && H264.type(n) != 8) cur.add(n) }
            flush()
            println("RTSP_SERVING $p aus=${aus.size}")
            val fps = args.getOrNull(4)?.toInt() ?: 15
            val logw = args.getOrNull(5)?.let { java.io.PrintWriter(java.io.BufferedWriter(java.io.FileWriter(it))) }
            var i = 0L
            val t0 = System.nanoTime()
            while (true) {
                val a = aus[(i % aus.size).toInt()]
                val due = t0 + i * 1_000_000_000L / fps
                val wait = (due - System.nanoTime()) / 1_000_000
                if (wait > 0) Thread.sleep(wait)
                srv.feed(a.first, i * 1_000_000L / fps, a.second)
                logw?.println("${i % aus.size}\t${System.currentTimeMillis()}")
                if (i % 30L == 0L) logw?.flush()
                i++
            }
        }
        "pair" -> {
            val r = MersadLink.pair(args[1], args[2].toInt(), args[3], "اختبار", args[4].toInt(), args[5], args.getOrNull(6)?.toInt() ?: 0)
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
    run {
        val nals = H264.splitNals(byteArrayOf(0,0,0,1,0x67,1,2, 0,0,1,0x68,3, 0,0,0,1,0x65,9,9,9))
        check("h264 split nals (3 and 4 byte start codes)", nals.size == 3 && nals[0].toList() == listOf<Byte>(0x67,1,2) && nals[1].toList() == listOf<Byte>(0x68,3) && H264.type(nals[2]) == 5)
    }
    // NV21 rotation: 4x2 image, Y = 0..7, chroma pairs (V,U) = (10,11),(12,13)
    run {
        val w = 4; val h = 2
        val src = byteArrayOf(0, 1, 2, 3, 4, 5, 6, 7, 10, 11, 12, 13)
        val r90 = Nv21.rotate(src, w, h, 90)   // new size 2x4: row0 = 4,0 ; row1 = 5,1 ; row2 = 6,2 ; row3 = 7,3
        check("nv21 rotate 90 luma", r90.take(8) == listOf<Byte>(4, 0, 5, 1, 6, 2, 7, 3))
        check("nv21 rotate 90 chroma", r90.drop(8) == listOf<Byte>(10, 11, 12, 13))
        val r270 = Nv21.rotate(src, w, h, 270) // row0 = 3,7 ; row1 = 2,6 ; row2 = 1,5 ; row3 = 0,4
        check("nv21 rotate 270 luma", r270.take(8) == listOf<Byte>(3, 7, 2, 6, 1, 5, 0, 4))
        check("nv21 rotate 270 chroma", r270.drop(8) == listOf<Byte>(12, 13, 10, 11))
        val r180 = Nv21.rotate(src, w, h, 180)
        check("nv21 rotate 180", r180.take(8) == listOf<Byte>(7, 6, 5, 4, 3, 2, 1, 0) && r180.drop(8) == listOf<Byte>(12, 13, 10, 11))
        check("nv21 90 then 270 is identity", Nv21.rotate(r90, h, w, 270).contentEquals(src))
    }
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
