package ye.mersad.rasd.core

import java.io.ByteArrayOutputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.Executors
import java.util.concurrent.LinkedBlockingQueue
import java.util.concurrent.TimeUnit
import java.util.concurrent.atomic.AtomicInteger

/** Splits an Annex-B H.264 buffer into NAL units (start codes removed). */
object H264 {
    fun splitNals(b: ByteArray): List<ByteArray> {
        val starts = ArrayList<Int>()      // index of first byte after a start code
        val codeAt = ArrayList<Int>()      // index where that start code begins
        var i = 0
        while (i + 2 < b.size) {
            if (b[i].toInt() == 0 && b[i + 1].toInt() == 0 && b[i + 2].toInt() == 1) { codeAt.add(i); starts.add(i + 3); i += 3 } else i++
        }
        val out = ArrayList<ByteArray>()
        for (k in starts.indices) {
            var end = if (k + 1 < starts.size) codeAt[k + 1] else b.size
            while (end > starts[k] && b[end - 1].toInt() == 0 && k + 1 < starts.size) end--   // 4-byte start code's leading zero
            if (end > starts[k]) out.add(b.copyOfRange(starts[k], end))
        }
        return out
    }
    fun type(nal: ByteArray) = nal[0].toInt() and 0x1F
}

/**
 * Minimal RTSP server for ONE H.264 video stream, RTP over TCP (interleaved).
 * UDP transport is refused with 461 so FFmpeg/OpenCV (MERSAD) fall back to TCP by themselves.
 * Auth: HTTP Basic on every request (any user, password = token).
 * Feed encoded access units with [feed]; set SPS/PPS with [setParams] (from the encoder's config buffer).
 */
class RtspServer(private val token: () -> String, private val maxClients: Int = 3, private val path: String = "/live") {
    private class Au(val data: ByteArray, val ptsUs: Long, val key: Boolean)

    private inner class Client(val sock: Socket) {
        val queue = LinkedBlockingQueue<Au>(45)
        @Volatile var playing = false
        @Volatile var needKey = true
        @Volatile var alive = true
        val out: OutputStream = sock.getOutputStream()
        var seq = (Math.random() * 60000).toInt()
        val ssrc = (Math.random() * Int.MAX_VALUE).toInt()
        val session = java.lang.Long.toHexString(System.nanoTime() and 0xFFFFFFFFFFL)
    }

    private var server: ServerSocket? = null
    private val pool = Executors.newCachedThreadPool { r -> Thread(r).apply { isDaemon = true } }
    private val clients = java.util.concurrent.CopyOnWriteArrayList<Client>()
    @Volatile private var running = false
    @Volatile private var sps: ByteArray? = null
    @Volatile private var pps: ByteArray? = null
    @Volatile private var lastKey: Au? = null
    private val connected = AtomicInteger(0)
    val activeClients: Int get() = clients.count { it.playing }
    val port: Int get() = server?.localPort ?: -1

    fun setParams(spsNal: ByteArray, ppsNal: ByteArray) { sps = spsNal; pps = ppsNal }
    fun hasParams() = sps != null && pps != null

    fun start(port: Int): Int {
        val s = ServerSocket()
        s.reuseAddress = true
        try { s.bind(InetSocketAddress(port)) } catch (e: IOException) { if (port == 0) throw e; s.close(); return start(0) }
        server = s; running = true
        pool.execute {
            while (running) {
                try {
                    val c = s.accept(); c.tcpNoDelay = true
                    if (connected.incrementAndGet() > maxClients) { connected.decrementAndGet(); c.close(); continue }
                    pool.execute { try { handle(c) } finally { connected.decrementAndGet() } }
                } catch (e: IOException) { if (running) continue else break }
            }
        }
        return s.localPort
    }

    fun stop() {
        running = false
        try { server?.close() } catch (_: IOException) {}
        server = null
        clients.forEach { it.alive = false; try { it.sock.close() } catch (_: IOException) {} }
        clients.clear()
    }

    /** One encoded frame in Annex-B form (start codes). */
    fun feed(annexB: ByteArray, ptsUs: Long, key: Boolean) {
        val au = Au(annexB, ptsUs, key)
        if (key) lastKey = au
        for (c in clients) {
            if (!c.playing || !c.alive) continue
            if (c.needKey && !key) continue
            if (key) c.needKey = false
            if (!c.queue.offer(au)) { c.queue.clear(); c.needKey = true }   // client too slow: drop until the next keyframe
        }
    }

    // ---------------- RTSP ----------------
    private fun readLine(i: InputStream): String? {
        val sb = StringBuilder()
        while (true) {
            val c = i.read()
            if (c < 0) return if (sb.isEmpty()) null else sb.toString()
            if (c == '\n'.code) return sb.toString().trimEnd('\r')
            sb.append(c.toChar())
            if (sb.length > 4096) throw IOException("line too long")
        }
    }

    private fun authOk(h: Map<String, String>): Boolean {
        val a = h["authorization"] ?: return false
        if (!a.startsWith("Basic ", ignoreCase = true)) return false
        return try {
            val pw = String(Base64.getDecoder().decode(a.substring(6).trim())).substringAfter(':', "")
            MessageDigest.isEqual(pw.toByteArray(), token().toByteArray())
        } catch (_: IllegalArgumentException) { false }
    }

    private fun reply(c: Client, code: Int, cseq: String, extra: String = "", body: String = "") {
        val msg = when (code) { 200 -> "OK"; 401 -> "Unauthorized"; 404 -> "Not Found"; 454 -> "Session Not Found"; 461 -> "Unsupported Transport"; 503 -> "Service Unavailable"; else -> "Error" }
        val sb = StringBuilder("RTSP/1.0 $code $msg\r\nCSeq: $cseq\r\nServer: Rasd\r\n")
        sb.append(extra)
        if (body.isNotEmpty()) sb.append("Content-Length: ${body.toByteArray().size}\r\n")
        sb.append("\r\n").append(body)
        synchronized(c.out) { c.out.write(sb.toString().toByteArray()); c.out.flush() }
    }

    private fun sdp(): String {
        val s = sps!!; val p = pps!!
        val b64 = Base64.getEncoder()
        val prof = if (s.size >= 4) "%02X%02X%02X".format(s[1], s[2], s[3]) else "42E01F"
        return "v=0\r\no=- 0 0 IN IP4 0.0.0.0\r\ns=Rasd\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\na=control:*\r\n" +
            "m=video 0 RTP/AVP 96\r\na=rtpmap:96 H264/90000\r\n" +
            "a=fmtp:96 packetization-mode=1;profile-level-id=$prof;sprop-parameter-sets=${b64.encodeToString(s)},${b64.encodeToString(p)}\r\n" +
            "a=control:streamid=0\r\n"
    }

    private fun handle(sock: Socket) {
        val c = Client(sock)
        var writer: Thread? = null
        try {
            sock.soTimeout = 30_000
            val inp = sock.getInputStream()
            clients.add(c)
            while (running && c.alive) {
                val reqLine = readLine(inp) ?: break
                if (reqLine.isBlank()) continue
                val parts = reqLine.split(' ')
                val h = HashMap<String, String>()
                while (true) {
                    val l = readLine(inp) ?: break
                    if (l.isEmpty()) break
                    val i = l.indexOf(':')
                    if (i > 0) h[l.substring(0, i).trim().lowercase()] = l.substring(i + 1).trim()
                    if (h.size > 40) return
                }
                val clen = h["content-length"]?.toIntOrNull() ?: 0
                if (clen in 1..4096) inp.readNBytes(clen)
                val cseq = h["cseq"] ?: "0"
                val method = parts[0]
                if (!authOk(h)) { reply(c, 401, cseq, "WWW-Authenticate: Basic realm=\"Rasd\"\r\n"); continue }
                val url = parts.getOrNull(1) ?: ""
                when (method) {
                    "OPTIONS" -> reply(c, 200, cseq, "Public: OPTIONS, DESCRIBE, SETUP, PLAY, PAUSE, GET_PARAMETER, TEARDOWN\r\n")
                    "DESCRIBE" -> {
                        if (!hasParams()) reply(c, 503, cseq)
                        else reply(c, 200, cseq, "Content-Base: ${url.trimEnd('/')}/\r\nContent-Type: application/sdp\r\n", sdp())
                    }
                    "SETUP" -> {
                        val tr = h["transport"] ?: ""
                        val m = Regex("interleaved=(\\d+)-(\\d+)").find(tr)
                        if (m == null || !tr.contains("TCP", ignoreCase = true)) reply(c, 461, cseq)
                        else reply(c, 200, cseq, "Transport: RTP/AVP/TCP;unicast;interleaved=${m.groupValues[1]}-${m.groupValues[2]}\r\nSession: ${c.session};timeout=60\r\n")
                    }
                    "PLAY" -> {
                        reply(c, 200, cseq, "Session: ${c.session}\r\nRange: npt=0.000-\r\n")
                        sock.soTimeout = 0
                        if (!c.playing) {
                            lastKey?.let { c.queue.offer(it); c.needKey = false }
                            c.playing = true
                            writer = Thread { writeLoop(c) }.apply { isDaemon = true; start() }
                        }
                    }
                    "PAUSE", "GET_PARAMETER", "SET_PARAMETER" -> reply(c, 200, cseq, "Session: ${c.session}\r\n")
                    "TEARDOWN" -> { reply(c, 200, cseq, "Session: ${c.session}\r\n"); break }
                    else -> reply(c, 404, cseq)
                }
            }
        } catch (_: IOException) {
        } finally {
            c.alive = false; clients.remove(c)
            try { sock.close() } catch (_: IOException) {}
        }
    }

    // ---------------- RTP / H.264 packetization (RFC 6184, mode 1) ----------------
    private fun writeLoop(c: Client) {
        try {
            while (c.alive && running) {
                val au = c.queue.poll(2, TimeUnit.SECONDS) ?: continue
                val buf = ByteArrayOutputStream(au.data.size + 256)
                packetize(c, au, buf)
                synchronized(c.out) { c.out.write(buf.toByteArray()); c.out.flush() }
            }
        } catch (_: IOException) { c.alive = false; try { c.sock.close() } catch (_: IOException) {} }
    }

    private fun packetize(c: Client, au: Au, out: ByteArrayOutputStream) {
        val ts = ((au.ptsUs * 9L) / 100L) and 0xFFFFFFFFL      // 90 kHz
        val nals = ArrayList<ByteArray>()
        val raw = H264.splitNals(au.data)
        if (au.key) {
            val hasParams = raw.any { H264.type(it) == 7 }
            if (!hasParams) { sps?.let { nals.add(it) }; pps?.let { nals.add(it) } }
        }
        for (n in raw) if (H264.type(n) != 9) nals.add(n)
        for ((idx, n) in nals.withIndex()) {
            val last = idx == nals.size - 1
            if (n.size <= MTU) rtp(c, out, ts, last, byteArrayOf(), n, 0, n.size)
            else {
                val ind = ((n[0].toInt() and 0xE0) or 28).toByte()
                val typ = n[0].toInt() and 0x1F
                var off = 1
                while (off < n.size) {
                    val len = minOf(MTU - 2, n.size - off)
                    val start = off == 1; val end = off + len >= n.size
                    val fh = ((if (start) 0x80 else 0) or (if (end) 0x40 else 0) or typ).toByte()
                    rtp(c, out, ts, last && end, byteArrayOf(ind, fh), n, off, len)
                    off += len
                }
            }
        }
    }

    private fun rtp(c: Client, out: ByteArrayOutputStream, ts: Long, marker: Boolean, pre: ByteArray, d: ByteArray, off: Int, len: Int) {
        val total = 12 + pre.size + len
        out.write('$'.code); out.write(0); out.write(total shr 8); out.write(total and 0xFF)
        out.write(0x80); out.write((if (marker) 0x80 else 0) or 96)
        c.seq = (c.seq + 1) and 0xFFFF
        out.write(c.seq shr 8); out.write(c.seq and 0xFF)
        out.write((ts shr 24).toInt() and 0xFF); out.write((ts shr 16).toInt() and 0xFF); out.write((ts shr 8).toInt() and 0xFF); out.write(ts.toInt() and 0xFF)
        out.write(c.ssrc ushr 24); out.write((c.ssrc shr 16) and 0xFF); out.write((c.ssrc shr 8) and 0xFF); out.write(c.ssrc and 0xFF)
        out.write(pre); out.write(d, off, len)
    }

    companion object { const val MTU = 1300 }
}
