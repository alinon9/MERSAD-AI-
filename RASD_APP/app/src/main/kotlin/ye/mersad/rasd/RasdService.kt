package ye.mersad.rasd

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.pm.ServiceInfo
import android.graphics.ImageFormat
import android.graphics.Rect
import android.graphics.YuvImage
import android.net.wifi.WifiManager
import android.os.Build
import android.os.PowerManager
import android.util.Size
import android.view.OrientationEventListener
import android.view.Surface
import android.hardware.camera2.CaptureRequest
import androidx.camera.camera2.interop.Camera2Interop
import androidx.camera.camera2.interop.ExperimentalCamera2Interop
import androidx.camera.core.CameraSelector
import androidx.camera.core.ImageAnalysis
import androidx.camera.core.ImageProxy
import androidx.camera.core.resolutionselector.AspectRatioStrategy
import androidx.camera.core.resolutionselector.ResolutionSelector
import androidx.camera.core.resolutionselector.ResolutionStrategy
import androidx.camera.lifecycle.ProcessCameraProvider
import androidx.core.app.NotificationCompat
import androidx.core.content.ContextCompat
import androidx.lifecycle.LifecycleService
import ye.mersad.rasd.core.FrameHub
import ye.mersad.rasd.core.MersadLink
import ye.mersad.rasd.core.RasdServer
import java.io.ByteArrayOutputStream
import java.net.Inet4Address
import java.net.NetworkInterface
import java.util.concurrent.Executors

/** Keeps the camera and the MJPEG server alive in the background (foreground service). */
class RasdService : LifecycleService() {
    companion object {
        val hub = FrameHub()
        @Volatile var running = false
        @Volatile var port = 0
        @Volatile var lastError: String? = null
        @Volatile var rtspPort = 0
        @Volatile var rtspReady = false
        @Volatile var h264Mode = false
        const val CH = "rasd_stream"
        const val ALERT_CH = "rasd_alerts"
        @Volatile var bridge: ye.mersad.rasd.core.MersadBridge? = null
        @Volatile var bridgeStatus = "غير مفعّل"

        /** Starts (or restarts) the Murssad bridge from the saved Murssad address and bridge token. */
        fun applyBridge(ctx: Context) {
            val p = Prefs(ctx)
            bridge?.stop(); bridge = null
            val tok = p.bridgeToken
            val addr = MersadLink.parseAddress(p.mersadAddr)
            if (tok.isBlank()) { bridgeStatus = "غير مفعّل"; return }
            if (!running || addr == null) { bridgeStatus = "بانتظار تشغيل البث والربط مع مرصاد"; return }
            val app = ctx.applicationContext
            val b = ye.mersad.rasd.core.MersadBridge(
                hub, addr.first, addr.second, tok, { p.deviceName }, p.bridgeSince,
                { p.bridgeSince = it },
                { a -> notifyAlert(app, a) },
                { s -> bridgeStatus = s },
            )
            bridge = b
            bridgeStatus = "جارٍ الاتصال بمرصاد"
            b.start()
        }

        /** Shows a Murssad alert on the phone (plate, camera, time, and a warning when the read is not confirmed). */
        fun notifyAlert(ctx: Context, a: ye.mersad.rasd.core.BridgeAlert) {
            val nm = ctx.getSystemService(NotificationManager::class.java)
            if (Build.VERSION.SDK_INT >= 26) nm.createNotificationChannel(NotificationChannel(ALERT_CH, "تنبيهات مرصاد", NotificationManager.IMPORTANCE_HIGH))
            val title = if (a.plate != null) "تنبيه: لوحة ${a.plate}" else "تنبيه: ${a.alertType.ifBlank { "جديد" }}"
            val lines = listOfNotNull(
                a.camera?.let { "الكاميرا: $it" },
                a.timeIso?.let { "الوقت: $it" },
                a.plateConfidence?.let { "الثقة: ${(it * 100).toInt()}%" },
                if (a.readConfirmed == false) "القراءة غير مؤكدة، راجع الصورة في مرصاد" else null,
            )
            val n = NotificationCompat.Builder(ctx, ALERT_CH)
                .setSmallIcon(android.R.drawable.ic_dialog_alert)
                .setContentTitle(title)
                .setContentText(lines.joinToString(" · "))
                .setStyle(NotificationCompat.BigTextStyle().bigText(lines.joinToString("\n")))
                .setAutoCancel(true)
                .build()
            nm.notify(1000 + (a.id % 100000).toInt(), n)
        }

        fun lanIp(): String? = try {
            NetworkInterface.getNetworkInterfaces().toList().filter { it.isUp && !it.isLoopback }
                .flatMap { it.inetAddresses.toList() }.filterIsInstance<Inet4Address>()
                .map { it.hostAddress ?: "" }.firstOrNull { it.startsWith("192.168.") || it.startsWith("10.") || it.startsWith("172.") }
                ?: NetworkInterface.getNetworkInterfaces().toList().filter { it.isUp && !it.isLoopback }
                    .flatMap { it.inetAddresses.toList() }.filterIsInstance<Inet4Address>().firstOrNull()?.hostAddress
        } catch (_: Exception) { null }

        fun start(ctx: Context) = ContextCompat.startForegroundService(ctx, Intent(ctx, RasdService::class.java))
        fun stop(ctx: Context) { ctx.stopService(Intent(ctx, RasdService::class.java)) }
    }

    private lateinit var prefs: Prefs
    private var server: RasdServer? = null
    private var rtsp: ye.mersad.rasd.core.RtspServer? = null
    private var enc: H264Encoder? = null
    private var lastJpegAt = 0L
    private val exec = Executors.newSingleThreadExecutor()
    private var provider: ProcessCameraProvider? = null
    private var analysis: ImageAnalysis? = null
    private var orient: OrientationEventListener? = null
    private var wake: PowerManager.WakeLock? = null
    private var wifi: WifiManager.WifiLock? = null
    private var lastFrameAt = 0L

    override fun onCreate() {
        super.onCreate()
        prefs = Prefs(this)
    }

    override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
        super.onStartCommand(intent, flags, startId)
        if (running) return START_STICKY
        goForeground()
        try {
            val srv = RasdServer(hub, { prefs.token }, { """{"app":"rasd","w":${hub.width},"h":${hub.height},"frames":${hub.framesTotal}}""" })
            port = srv.start(prefs.port)
            prefs.port = port
            server = srv
            h264Mode = prefs.h264
            if (h264Mode) {
                val r = ye.mersad.rasd.core.RtspServer({ prefs.token })
                rtspPort = r.start(prefs.rtspPort); prefs.rtspPort = rtspPort
                rtsp = r; enc = H264Encoder(r)
            } else { rtspPort = 0 }
            acquireLocks()
            bindCamera()
            running = true
            lastError = null
            applyBridge(this)
        } catch (e: Exception) {
            lastError = e.message ?: "تعذّر التشغيل"
            stopSelf()
        }
        return START_STICKY
    }

    private fun goForeground() {
        val nm = getSystemService(NotificationManager::class.java)
        if (Build.VERSION.SDK_INT >= 26) nm.createNotificationChannel(NotificationChannel(CH, "بث الكاميرا", NotificationManager.IMPORTANCE_LOW))
        val pi = PendingIntent.getActivity(this, 0, Intent(this, MainActivity::class.java), PendingIntent.FLAG_IMMUTABLE)
        val n: Notification = NotificationCompat.Builder(this, CH)
            .setSmallIcon(android.R.drawable.ic_menu_camera)
            .setContentTitle("رصد يبث الكاميرا")
            .setContentText("الكاميرا متاحة لمرصاد على الشبكة المحلية")
            .setOngoing(true).setContentIntent(pi).build()
        if (Build.VERSION.SDK_INT >= 29) startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA) else startForeground(1, n)
    }

    private fun acquireLocks() {
        wake = getSystemService(PowerManager::class.java).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "rasd:stream").apply { acquire() }
        @Suppress("DEPRECATION")
        wifi = (applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager)
            .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "rasd:wifi").apply { acquire() }
    }

    private fun bindCamera() {
        val fut = ProcessCameraProvider.getInstance(this)
        fut.addListener({
            try {
                val p = fut.get(); provider = p
                val (w, h) = prefs.size
                val ab = ImageAnalysis.Builder()
                @OptIn(ExperimentalCamera2Interop::class)
                Camera2Interop.Extender(ab).apply {
                    // video-style continuous autofocus, high quality sharpening/denoise, electronic stabilization (ignored if the phone lacks them)
                    setCaptureRequestOption(CaptureRequest.CONTROL_AF_MODE, CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO)
                    setCaptureRequestOption(CaptureRequest.EDGE_MODE, CaptureRequest.EDGE_MODE_HIGH_QUALITY)
                    setCaptureRequestOption(CaptureRequest.NOISE_REDUCTION_MODE, CaptureRequest.NOISE_REDUCTION_MODE_HIGH_QUALITY)
                    setCaptureRequestOption(CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE, CaptureRequest.CONTROL_VIDEO_STABILIZATION_MODE_ON)
                    setCaptureRequestOption(CaptureRequest.CONTROL_AE_MODE, CaptureRequest.CONTROL_AE_MODE_ON)
                }
                val an = ab
                    .setResolutionSelector(ResolutionSelector.Builder()
                        .setAspectRatioStrategy(AspectRatioStrategy.RATIO_16_9_FALLBACK_AUTO_STRATEGY)
                        .setResolutionStrategy(ResolutionStrategy(Size(w, h), ResolutionStrategy.FALLBACK_RULE_CLOSEST_HIGHER_THEN_LOWER)).build())
                    .setBackpressureStrategy(ImageAnalysis.STRATEGY_KEEP_ONLY_LATEST)
                    .build()
                an.setAnalyzer(exec) { img -> onFrame(img) }
                analysis = an
                orient = object : OrientationEventListener(this) {
                    override fun onOrientationChanged(o: Int) {
                        if (o == ORIENTATION_UNKNOWN) return
                        analysis?.targetRotation = when { o >= 315 || o < 45 -> Surface.ROTATION_0; o < 135 -> Surface.ROTATION_270; o < 225 -> Surface.ROTATION_180; else -> Surface.ROTATION_90 }
                    }
                }.also { if (it.canDetectOrientation()) it.enable() }
                p.unbindAll()
                p.bindToLifecycle(this, if (prefs.front) CameraSelector.DEFAULT_FRONT_CAMERA else CameraSelector.DEFAULT_BACK_CAMERA, an)
            } catch (e: Exception) { lastError = "الكاميرا: " + (e.message ?: "تعذّر الفتح"); stopSelf() }
        }, ContextCompat.getMainExecutor(this))
    }

    private fun onFrame(img: ImageProxy) {
        try {
            val now = System.currentTimeMillis()
            // 0.85 margin: camera timestamps jitter, a strict check would drop every other frame and lower the real fps
            if (now - lastFrameAt < (850L / prefs.fps)) return
            lastFrameAt = now
            var w = img.width; var h = img.height
            var nv = Yuv.toNv21(img)
            val rot = img.imageInfo.rotationDegrees
            if (rot != 0) { nv = ye.mersad.rasd.core.Nv21.rotate(nv, w, h, rot); if (rot == 90 || rot == 270) { val t = w; w = h; h = t } }
            val e = enc
            if (e != null) {
                if (e.ensure(w, h, prefs.fps, Prefs.BPP[prefs.qIndex.coerceIn(0, Prefs.BPP.lastIndex)])) {
                    e.encode(nv, w, h, System.nanoTime() / 1000)
                    rtspReady = rtsp?.hasParams() == true
                } else if (e.lastError != null) lastError = "H.264: " + e.lastError
            }
            // MJPEG: full rate when it is the chosen mode; in H.264 mode only a few frames/s for the preview and /snapshot
            if (e == null || now - lastJpegAt >= 125) {
                lastJpegAt = now
                val bos = ByteArrayOutputStream(256 * 1024)
                YuvImage(nv, ImageFormat.NV21, w, h, null).compressToJpeg(Rect(0, 0, w, h), prefs.quality, bos)
                hub.publish(bos.toByteArray(), w, h)
            }
        } catch (ex: Exception) { lastError = ex.message } finally { img.close() }
    }

    override fun onDestroy() {
        running = false
        bridge?.stop(); bridge = null; bridgeStatus = "متوقف"
        orient?.disable()
        try { provider?.unbindAll() } catch (_: Exception) {}
        server?.stop(); server = null
        try { rtsp?.stop() } catch (_: Exception) {}; rtsp = null
        try { enc?.release() } catch (_: Exception) {}; enc = null
        rtspReady = false; rtspPort = 0; h264Mode = false
        try { wake?.release() } catch (_: Exception) {}
        try { wifi?.release() } catch (_: Exception) {}
        exec.shutdown()
        super.onDestroy()
    }
}
