package ye.mersad.rasd

import android.content.Context
import ye.mersad.rasd.core.Token

/** Stream settings. Defaults match what MERSAD reads well: 1280x720, 15 fps, JPEG 75. */
class Prefs(ctx: Context) {
    private val sp = ctx.getSharedPreferences("rasd", Context.MODE_PRIVATE)
    var token: String
        get() = sp.getString("token", null) ?: Token.generate().also { sp.edit().putString("token", it).apply() }
        set(v) = sp.edit().putString("token", v).apply()
    var port: Int get() = sp.getInt("port", 8080); set(v) = sp.edit().putInt("port", v).apply()
    var resIndex: Int get() = sp.getInt("res", 1); set(v) = sp.edit().putInt("res", v).apply()
    var fpsIndex: Int get() = sp.getInt("fps2", 3); set(v) = sp.edit().putInt("fps2", v).apply()
    var front: Boolean get() = sp.getBoolean("front", false); set(v) = sp.edit().putBoolean("front", v).apply()
    var quality: Int get() = sp.getInt("q", 75); set(v) = sp.edit().putInt("q", v).apply()
    var mersadAddr: String get() = sp.getString("mersad", "") ?: ""; set(v) = sp.edit().putString("mersad", v).apply()
    var deviceName: String get() = sp.getString("dname", null) ?: android.os.Build.MODEL.take(20); set(v) = sp.edit().putString("dname", v).apply()

    companion object {
        val RES = listOf("640×360 (خفيف)" to (640 to 360), "1280×720 (موصى به)" to (1280 to 720), "1920×1080 (دقة عالية)" to (1920 to 1080))
        val FPS = listOf(5, 8, 12, 15, 20, 30)
    }
    val size get() = RES[resIndex.coerceIn(0, RES.lastIndex)].second
    val fps get() = FPS[fpsIndex.coerceIn(0, FPS.lastIndex)]
}
