package ye.mersad.rasd

import android.content.Context
import ye.mersad.rasd.core.Token

/** Stream settings. Defaults match what MERSAD reads well: 1920x1080, 15 fps, JPEG 90 (high quality; lower in settings if Wi-Fi is weak). */
class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("rasd", Context.MODE_PRIVATE)
    var token: String
        get() = sp.getString("token", null) ?: Token.generate().also { sp.edit().putString("token", it).apply() }
        set(v) = sp.edit().putString("token", v).apply()
    var port: Int get() = sp.getInt("port", 8080); set(v) = sp.edit().putInt("port", v).apply()
    var resIndex: Int get() = sp.getInt("res2", 2); set(v) = sp.edit().putInt("res2", v).apply()
    var fpsIndex: Int get() = sp.getInt("fps3", 3); set(v) = sp.edit().putInt("fps3", v).apply()
    var h264: Boolean get() = sp.getBoolean("h264", true); set(v) = sp.edit().putBoolean("h264", v).apply()
    var rtspPort: Int get() = sp.getInt("rtsp", 8554); set(v) = sp.edit().putInt("rtsp", v).apply()
    var front: Boolean get() = sp.getBoolean("front", false); set(v) = sp.edit().putBoolean("front", v).apply()
    var qIndex: Int get() = sp.getInt("q2", 2); set(v) = sp.edit().putInt("q2", v).apply()
    val quality get() = QUAL[qIndex.coerceIn(0, QUAL.lastIndex)].second
    var mersadAddr: String get() = sp.getString("mersad", "") ?: ""; set(v) = sp.edit().putString("mersad", v).apply()
    var deviceName: String get() = sp.getString("dname", null) ?: android.os.Build.MODEL.take(20); set(v) = sp.edit().putString("dname", v).apply()
    /** Token the member sets both here and in Murssad (sent as X-Mersad-Token). Empty = bridge off. */
    var bridgeToken: String get() = sp.getString("bridge_token", "") ?: ""; set(v) = sp.edit().putString("bridge_token", v.trim()).apply()
    /** Newest mersad.alert.v1 alert_id already shown on the phone. -1 = not linked yet (starts at the newest alert). */
    var bridgeSince: Long get() = sp.getLong("bridge_since", -1L); set(v) = sp.edit().putLong("bridge_since", v).apply()

    companion object {
        val BPP = listOf(0.08, 0.12, 0.17, 0.25)   // H.264 bits per pixel per frame for each quality step
        val QUAL = listOf("عادية (70)" to 70, "جيدة (82)" to 82, "عالية (90)" to 90, "عالية جداً (95)" to 95)
        val RES = listOf("640×360 (خفيف)" to (640 to 360), "1280×720 (موصى به)" to (1280 to 720), "1920×1080 (عالية)" to (1920 to 1080), "2560×1440 (عالية جداً)" to (2560 to 1440), "3840×2160 (الأقصى المتاح)" to (3840 to 2160))
        val FPS = listOf(5, 8, 12, 15, 20, 30)
    }
    val size get() = RES[resIndex.coerceIn(0, RES.lastIndex)].second
    val fps get() = FPS[fpsIndex.coerceIn(0, FPS.lastIndex)]
}
