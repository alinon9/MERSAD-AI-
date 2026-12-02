package ye.mersad.rasd.core

import java.io.BufferedInputStream
import java.io.IOException
import java.io.OutputStream
import java.net.InetSocketAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URLDecoder
import java.security.MessageDigest
import java.util.Base64
import java.util.concurrent.Executors
import java.util.concurrent.atomic.AtomicInteger

/**
 * Tiny HTTP server that exposes the phone camera as MJPEG.
 *   GET /video     multipart/x-mixed-replace (boundary=frame)
 *   GET /snapshot  one JPEG
 *   GET /status    JSON
 * Auth: HTTP Basic (any user, password = token) or ?t=TOKEN. No token, no stream.
 */
class RasdServer(
    private val hub: FrameHub,
    private val token: () -> String,
    private val info: () -> String = { "{}" },
    private val maxClients: Int = 4,
) {
    private var server: ServerSocket? = null
    private val pool = Executors.newCachedThreadPool()
    private val clients = AtomicInteger(0)
    @Volatile private var running = false
    val activeClients: Int get() = clients.get()
    val port: Int get() = server?.localPort ?: -1

    /** Binds [port]; 0 picks a free port. Falls back to a free port if [port] is taken. */
    fun start(port: Int): Int {
        val s = ServerSocket()
        s.reuseAddress = true
        try { s.bind(InetSocketAddress(port)) } catch (e: IOException) { if (port == 0) throw e; s.close(); return start(0) }
        server = s
        running = true
        pool.execute {
            while (running) {
                try {
                    val c = s.accept()
                    c.tcpNoDelay = true
                    pool.execute { handle(c) }
                } catch (e: IOException) { if (running) continue else break }
            }
        }
        return s.localPort
    }

    fun stop() {
        running = false
        try { server?.close() } catch (_: IOException) {}
        server = null
    }

    private fun authOk(headers: Map<String, String>, query: Map<String, String>): Boolean {
        val want = token().toByteArray()
        query["t"]?.let { if (MessageDigest.isEqual(it.toByteArray(), want)) return true }
        val a = headers["authorization"] ?: return false
        if (!a.startsWith("Basic ", ignoreCase = true)) return false
        return try {
            val dec = String(Base64.getDecoder().decode(a.substring(6).trim()))
            val pw = dec.substringAfter(':', "")
            MessageDigest.isEqual(pw.toByteArray(), want)
        } catch (_: IllegalArgumentException) { false }
    }

    private fun handle(sock: Socket) {
        sock.soTimeout = 10_000
        try { sock.tcpNoDelay = true; sock.sendBufferSize = 512 * 1024 } catch (_: Exception) {}
        try {
            sock.use { s ->
                val inp = BufferedInputStream(s.getInputStream())
                val out = s.getOutputStream()
                val reqLine = readLine(inp) ?: return
                val parts = reqLine.split(' ')
                if (parts.size < 2 || parts[0] != "GET") { respond(out, 405, "text/plain", "method not allowed".toByteArray()); return }
                val headers = HashMap<String, String>()
                while (true) {
                    val l = readLine(inp) ?: break
                    if (l.isEmpty()) break
                    val i = l.indexOf(':')
                    if (i > 0) headers[l.substring(0, i).trim().lowercase()] = l.substring(i + 1).trim()
                    if (headers.size > 40) return
                }
                val path = parts[1].substringBefore('?')
                val query = parts[1].substringAfter('?', "").split('&').filter { it.contains('=') }
                    .associate { URLDecoder.decode(it.substringBefore('='), "UTF-8") to URLDecoder.decode(it.substringAfter('='), "UTF-8") }
                if (!authOk(headers, query)) {
                    val b = "unauthorized".toByteArray()
                    out.write(("HTTP/1.1 401 Unauthorized\r\nWWW-Authenticate: Basic realm=\"Rasd\"\r\nContent-Length: ${b.size}\r\nConnection: close\r\n\r\n").toByteArray())
                    out.write(b); out.flush(); return
                }
                when (path) {
                    "/video" -> streamVideo(s, out)
                    "/snapshot" -> {
                        val j = hub.jpeg
                        if (j == null) respond(out, 503, "text/plain", "no frame yet".toByteArray()) else respond(out, 200, "image/jpeg", j)
                    }
                    "/status" -> respond(out, 200, "application/json", info().toByteArray())
                    "/", "/index.html" -> respond(out, 200, "text/html; charset=utf-8",
                        "<!doctype html><meta charset=utf-8><title>Rasd</title><body style='margin:0;background:#0a1120'><img src='/video?t=${query["t"] ?: ""}' style='width:100%'>".toByteArray())
                    else -> respond(out, 404, "text/plain", "not found".toByteArray())
                }
            }
        } catch (_: IOException) {
        }
    }

    private fun streamVideo(s: Socket, out: OutputStream) {
        if (clients.incrementAndGet() > maxClients) { clients.decrementAndGet(); respond(out, 503, "text/plain", "too many clients".toByteArray()); return }
        try {
            s.soTimeout = 0
            out.write(("HTTP/1.1 200 OK\r\nContent-Type: multipart/x-mixed-replace; boundary=frame\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n").toByteArray())
            var last = -1L
            while (running && !s.isClosed) {
                val f = hub.await(last, 5_000) ?: continue   // no new frame: keep waiting (camera paused)
                last = f.first
                out.write("--frame\r\nContent-Type: image/jpeg\r\nContent-Length: ${f.second.size}\r\n\r\n".toByteArray())
                out.write(f.second); out.write("\r\n".toByteArray()); out.flush()
            }
        } finally { clients.decrementAndGet() }
    }

    private fun respond(out: OutputStream, code: Int, ctype: String, body: ByteArray) {
        val msg = when (code) { 200 -> "OK"; 404 -> "Not Found"; 405 -> "Method Not Allowed"; 503 -> "Service Unavailable"; else -> "Error" }
        out.write("HTTP/1.1 $code $msg\r\nContent-Type: $ctype\r\nContent-Length: ${body.size}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n".toByteArray())
        out.write(body); out.flush()
    }

    private fun readLine(i: BufferedInputStream): String? {
        val sb = StringBuilder()
        while (true) {
            val c = i.read()
            if (c < 0) return if (sb.isEmpty()) null else sb.toString()
            if (c == '\n'.code) return sb.toString().trimEnd('\r')
            sb.append(c.toChar())
            if (sb.length > 4096) throw IOException("line too long")
        }
    }
}
