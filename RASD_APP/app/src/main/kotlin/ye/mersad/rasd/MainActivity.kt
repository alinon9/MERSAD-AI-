package ye.mersad.rasd

import android.Manifest
import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import android.content.pm.PackageManager
import android.graphics.BitmapFactory
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.os.Build
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.*
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AlertDialog
import androidx.appcompat.app.AppCompatActivity
import androidx.core.content.ContextCompat
import ye.mersad.rasd.core.MersadLink
import kotlin.concurrent.thread

class MainActivity : AppCompatActivity() {
    private val INK = Color.parseColor("#0A1120"); private val PAN = Color.parseColor("#111A2E")
    private val PAN2 = Color.parseColor("#17233B"); private val LN = Color.parseColor("#223153")
    private val TX = Color.parseColor("#E7EDF8"); private val MU = Color.parseColor("#8696B3")
    private val SIG = Color.parseColor("#38D0E8"); private val GRN = Color.parseColor("#35D39A"); private val RED = Color.parseColor("#FF5D6C")

    private lateinit var prefs: Prefs
    private lateinit var preview: ImageView
    private lateinit var status: TextView
    private lateinit var toggle: Button
    private lateinit var addr: TextView
    private lateinit var tokenInfo: TextView
    private val ui = Handler(Looper.getMainLooper())
    private var tick = 0
    private var pendingStart = false

    private val permLauncher = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) { r ->
        if (r[Manifest.permission.CAMERA] == true || hasCamera()) { if (pendingStart) { pendingStart = false; RasdService.start(this) } }
        else toast("بدون إذن الكاميرا لا يمكن بدء البث")
    }

    private fun hasCamera() = ContextCompat.checkSelfPermission(this, Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED
    private fun dp(v: Int) = (v * resources.displayMetrics.density).toInt()
    private fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()

    private fun bg(color: Int, r: Int = 14, stroke: Int = 0) = GradientDrawable().apply {
        setColor(color); cornerRadius = dp(r).toFloat(); if (stroke != 0) setStroke(dp(1), stroke)
    }
    private fun tv(t: String, size: Float = 14f, color: Int = TX, bold: Boolean = false) = TextView(this).apply {
        text = t; textSize = size; setTextColor(color); if (bold) typeface = Typeface.DEFAULT_BOLD
    }
    private fun btn(t: String, primary: Boolean, onClick: () -> Unit) = Button(this).apply {
        text = t; isAllCaps = false; textSize = 15f; setTextColor(if (primary) INK else TX); typeface = Typeface.DEFAULT_BOLD
        background = bg(if (primary) SIG else PAN2, 12, if (primary) 0 else LN)
        minimumHeight = dp(50); stateListAnimator = null
        setOnClickListener { onClick() }
    }
    private fun card(vararg views: View) = LinearLayout(this).apply {
        orientation = LinearLayout.VERTICAL; background = bg(PAN, 16, LN); setPadding(dp(16), dp(14), dp(16), dp(14))
        layoutParams = LinearLayout.LayoutParams(-1, -2).apply { topMargin = dp(12) }
        views.forEach { addView(it) }
    }
    private fun gap(h: Int) = View(this).apply { layoutParams = LinearLayout.LayoutParams(-1, dp(h)) }

    private lateinit var root: FrameLayout
    private lateinit var topBar: View
    private lateinit var idle: View
    private var alive = false
    private var lastSeq = -1L
    private var hideAt = 0L

    private fun glass(r: Int = 14) = bg(Color.parseColor("#B30A1120"), r, Color.parseColor("#33FFFFFF"))
    private fun lp(w: Int, h: Int, g: Int, m: Int = 0) = FrameLayout.LayoutParams(w, h, g).apply { setMargins(dp(m), dp(m), dp(m), dp(m)) }

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        prefs = Prefs(this)
        window.addFlags(android.view.WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        androidx.core.view.WindowCompat.setDecorFitsSystemWindows(window, false)
        androidx.core.view.WindowInsetsControllerCompat(window, window.decorView).apply {
            hide(androidx.core.view.WindowInsetsCompat.Type.systemBars())
            systemBarsBehavior = androidx.core.view.WindowInsetsControllerCompat.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE
        }
        root = FrameLayout(this).apply { setBackgroundColor(Color.BLACK); layoutDirection = View.LAYOUT_DIRECTION_RTL }
        // camera view: fills the whole screen
        preview = ImageView(this).apply { scaleType = ImageView.ScaleType.CENTER_CROP; setBackgroundColor(Color.BLACK) }
        root.addView(preview, FrameLayout.LayoutParams(-1, -1))
        root.setOnClickListener { showControls() }
        preview.setOnClickListener { showControls() }
        // idle screen (stream stopped)
        status = tv("البث متوقف", 13f, MU)
        idle = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL; gravity = Gravity.CENTER; setBackgroundColor(INK)
            addView(tv("رصد", 38f, TX, true).apply { gravity = Gravity.CENTER })
            addView(tv("يحوّل جوالك إلى كاميرا شبكة لبرنامج مرصاد", 13f, MU).apply { gravity = Gravity.CENTER; setPadding(0, dp(6), 0, 0) })
        }
        root.addView(idle, FrameLayout.LayoutParams(-1, -1))
        // top bar: status + address + copy + settings (appears on tap)
        addr = tv("—", 13f, SIG, true).apply { typeface = Typeface.MONOSPACE; layoutDirection = View.LAYOUT_DIRECTION_LTR; textAlignment = View.TEXT_ALIGNMENT_VIEW_START }
        tokenInfo = tv("", 11f, MU)
        val gear = TextView(this).apply {
            text = "⚙"; textSize = 22f; setTextColor(TX); gravity = Gravity.CENTER; background = bg(PAN2, 12, LN)
            layoutParams = LinearLayout.LayoutParams(dp(48), dp(48)).apply { marginStart = dp(10) }
            setOnClickListener { showSettings() }
        }
        val info = LinearLayout(this).apply {
            orientation = LinearLayout.VERTICAL
            layoutParams = LinearLayout.LayoutParams(0, -2, 1f)
            addView(status); addView(addr); addView(tokenInfo)
        }
        val copyB = TextView(this).apply {
            text = "نسخ"; textSize = 13f; setTextColor(TX); gravity = Gravity.CENTER; background = bg(PAN2, 12, LN)
            layoutParams = LinearLayout.LayoutParams(dp(56), dp(48)).apply { marginStart = dp(10) }
            setOnClickListener { copyUrl() }
        }
        topBar = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL; background = glass(16); setPadding(dp(14), dp(10), dp(10), dp(10))
            addView(info); addView(copyB); addView(gear)
        }
        root.addView(topBar, lp(-1, -2, Gravity.TOP, 12).apply { topMargin = dp(32) })
        // bottom bar: start/stop + link
        toggle = btn("تشغيل البث", true) { toggleStream() }
        val link = btn("ربط مرصاد", false) { showLinkDialog() }
        val bottom = LinearLayout(this).apply {
            orientation = LinearLayout.HORIZONTAL; setPadding(dp(10), dp(10), dp(10), dp(10)); background = glass(18)
            addView(toggle, LinearLayout.LayoutParams(0, -2, 1f).apply { marginEnd = dp(8) })
            addView(link, LinearLayout.LayoutParams(0, -2, 1f))
        }
        root.addView(bottom, lp(-1, -2, Gravity.BOTTOM, 12).apply { bottomMargin = dp(24) })
        setContentView(root)
        ui.post(object : Runnable { override fun run() { refresh(); ui.postDelayed(this, 300) } })
    }

    override fun onStart() { super.onStart(); startPreviewLoop() }
    override fun onStop() { alive = false; super.onStop() }

    private fun showControls() { topBar.visibility = View.VISIBLE; hideAt = System.currentTimeMillis() + 5000 }

    /** Decodes the newest streamed frame on a worker thread (small size) so the main thread stays free. */
    private fun startPreviewLoop() {
        if (alive) return
        alive = true
        thread {
            while (alive) {
                try {
                    if (RasdService.running && RasdService.hub.seq != lastSeq) {
                        val f = RasdService.hub.jpeg; lastSeq = RasdService.hub.seq
                        if (f != null) {
                            val o = BitmapFactory.Options().apply { inSampleSize = if (RasdService.hub.width >= 1600) 4 else 2 }
                            val bmp = BitmapFactory.decodeByteArray(f, 0, f.size, o)
                            if (bmp != null) runOnUiThread { preview.setImageBitmap(bmp) }
                        }
                    }
                    Thread.sleep(90)
                } catch (_: Exception) {}
            }
        }
    }

    private fun showSettings() {
        val lay = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(20), dp(16), dp(20), dp(8)); setBackgroundColor(PAN); layoutDirection = View.LAYOUT_DIRECTION_RTL }
        lay.addView(labeled("نوع البث", spinner(listOf("H.264 (أسلس وأوضح)", "MJPEG (احتياطي)"), if (prefs.h264) 0 else 1) { prefs.h264 = it == 0; restartIfRunning() }))
        lay.addView(labeled("الدقة", spinner(Prefs.RES.map { it.first }, prefs.resIndex) { prefs.resIndex = it; restartIfRunning() }))
        lay.addView(labeled("الإطارات في الثانية", spinner(Prefs.FPS.map { "$it" }, prefs.fpsIndex) { prefs.fpsIndex = it; restartIfRunning() }))
        lay.addView(labeled("جودة الصورة", spinner(Prefs.QUAL.map { it.first }, prefs.qIndex) { prefs.qIndex = it; restartIfRunning() }))
        lay.addView(labeled("الكاميرا", spinner(listOf("الخلفية", "الأمامية"), if (prefs.front) 1 else 0) { prefs.front = it == 1; restartIfRunning() }))
        lay.addView(tv("H.264 يعطي صورة أوضح وأسلس بشبكة أخف من MJPEG. ارجع لـMJPEG إذا واجهت مشكلة. الأفضل: 1920×1080 مع جودة 90. إذا تقطّع البث نزّل الدقة أو الإطارات. إذا الجوال لا يدعم الدقة المختارة يستخدم أقرب دقة متاحة. ثبّت الجوال وأبقِه على الشاحن.", 12f, MU).apply { setPadding(0, dp(10), 0, 0) })
        AlertDialog.Builder(this).setTitle("إعدادات البث").setView(lay).setPositiveButton("تم", null).show()
    }

    private fun labeled(label: String, s: View) = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
        addView(tv(label, 13f, MU).apply { layoutParams = LinearLayout.LayoutParams(0, -2, 1f) })
        addView(s.apply { layoutParams = LinearLayout.LayoutParams(0, -2, 1.6f) })
    }
    private fun spinner(items: List<String>, sel: Int, onSel: (Int) -> Unit) = Spinner(this).apply {
        adapter = object : ArrayAdapter<String>(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, items) {
            override fun getView(p: Int, v: View?, g: ViewGroup): View = (super.getView(p, v, g) as TextView).apply { setTextColor(TX) }
            override fun getDropDownView(p: Int, v: View?, g: ViewGroup): View = (super.getDropDownView(p, v, g) as TextView).apply { setTextColor(TX); setBackgroundColor(PAN2) }
        }
        setSelection(sel)
        var first = true
        onItemSelectedListener = object : AdapterView.OnItemSelectedListener {
            override fun onItemSelected(p: AdapterView<*>?, v: View?, pos: Int, id: Long) { if (first) { first = false; return }; onSel(pos) }
            override fun onNothingSelected(p: AdapterView<*>?) {}
        }
    }

    private fun restartIfRunning() {
        if (!RasdService.running) return
        RasdService.stop(this)
        ui.postDelayed({ RasdService.start(this) }, 700)
    }

    private fun toggleStream() {
        if (RasdService.running) { RasdService.stop(this); return }
        startStream()
    }

    private fun startStream() {
        val perms = mutableListOf(Manifest.permission.CAMERA)
        if (Build.VERSION.SDK_INT >= 33) perms += Manifest.permission.POST_NOTIFICATIONS
        if (hasCamera()) RasdService.start(this) else { pendingStart = true; permLauncher.launch(perms.toTypedArray()) }
    }

    private fun streamUrl(withToken: Boolean): String? {
        val ip = RasdService.lanIp() ?: return null
        if (RasdService.running && RasdService.h264Mode && RasdService.rtspPort > 0)
            return if (withToken) "rtsp://rasd:${prefs.token}@$ip:${RasdService.rtspPort}/live" else "rtsp://$ip:${RasdService.rtspPort}/live"
        val p = if (RasdService.port > 0) RasdService.port else prefs.port
        return if (withToken) "http://rasd:${prefs.token}@$ip:$p/video" else "http://$ip:$p/video"
    }

    private fun copyUrl() {
        val u = streamUrl(true) ?: return toast("لا يوجد اتصال واي فاي")
        (getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(ClipData.newPlainText("rasd", u))
        toast("تم نسخ رابط البث مع الرمز السري. لا تشاركه مع أحد.")
    }

    private fun refresh() {
        val on = RasdService.running
        toggle.text = if (on) "إيقاف البث" else "تشغيل البث"
        toggle.background = bg(if (on) RED else SIG, 12)
        toggle.setTextColor(INK)
        val err = RasdService.lastError
        val live = on && RasdService.hub.jpeg != null
        status.text = when {
            live -> "البث يعمل · ${RasdService.hub.width}×${RasdService.hub.height}"
            on -> "جارٍ فتح الكاميرا..."
            err != null -> err
            else -> "البث متوقف"
        }
        status.setTextColor(if (on) GRN else if (err != null) RED else MU)
        if (RasdService.bridgeStatus != "غير مفعّل") status.text = "${status.text} · مرصاد: ${RasdService.bridgeStatus}"
        val u = streamUrl(false)
        addr.text = if (u == null) "لا يوجد اتصال بالواي فاي" else u
        tokenInfo.text = if (on) "الرابط محمي برمز سري. استخدم «نسخ» أو «ربط مرصاد»." else "شغّل البث ليظهر العنوان الفعلي."
        idle.visibility = if (live) View.GONE else View.VISIBLE
        // controls: always shown while stopped; while streaming they hide after a few seconds until you tap the screen
        if (!live) topBar.visibility = View.VISIBLE
        else if (topBar.visibility == View.VISIBLE && hideAt != 0L && System.currentTimeMillis() > hideAt) topBar.visibility = View.GONE
        else if (hideAt == 0L) hideAt = System.currentTimeMillis() + 5000
        if (!on) { lastSeq = -1L; hideAt = 0L }
    }

    // ---------- «ربط مرصاد» ----------
    private fun showLinkDialog() {
        val lay = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(20), dp(16), dp(20), dp(4)); layoutDirection = View.LAYOUT_DIRECTION_RTL }
        val st = tv("افتح مرصاد على الكمبيوتر ← «ربط رصد» ← «بدء الاقتران»، ثم أدخل الرمز هنا.", 13f, Color.DKGRAY)
        val addrIn = EditText(this).apply { hint = "عنوان مرصاد، مثال 192.168.1.5:8000"; setText(prefs.mersadAddr); inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI; layoutDirection = View.LAYOUT_DIRECTION_LTR; textAlignment = View.TEXT_ALIGNMENT_VIEW_START }
        val codeIn = EditText(this).apply { hint = "رمز الاقتران (6 أرقام)"; inputType = InputType.TYPE_CLASS_NUMBER; filters = arrayOf(android.text.InputFilter.LengthFilter(6)); textSize = 22f; gravity = Gravity.CENTER; layoutDirection = View.LAYOUT_DIRECTION_LTR }
        val tokIn = EditText(this).apply { hint = "رمز التنبيهات (نفس الرمز في مرصاد)"; setText(prefs.bridgeToken); inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_PASSWORD; layoutDirection = View.LAYOUT_DIRECTION_LTR }
        val res = tv("", 13f, Color.DKGRAY).apply { setPadding(0, dp(8), 0, 0) }
        lay.addView(st); lay.addView(addrIn); lay.addView(codeIn); lay.addView(tokIn); lay.addView(res)
        val dlg = AlertDialog.Builder(this).setTitle("ربط مرصاد").setView(lay)
            .setPositiveButton("ربط", null).setNegativeButton("إغلاق", null).create()
        dlg.show()
        // closing the dialog saves the alert token and restarts the Murssad bridge with it
        dlg.setOnDismissListener { prefs.bridgeToken = tokIn.text.toString(); RasdService.applyBridge(this) }
        val ok = dlg.getButton(AlertDialog.BUTTON_POSITIVE)
        // discovery
        res.text = "جارٍ البحث عن مرصاد على الشبكة..."
        thread {
            val hosts = try { MersadLink.discover(2500) } catch (_: Exception) { emptyList() }
            runOnUiThread {
                if (hosts.isNotEmpty()) { addrIn.setText("${hosts[0].host}:${hosts[0].port}"); res.text = "تم العثور على مرصاد تلقائياً: ${hosts[0].host}" }
                else res.text = "لم يُعثر على مرصاد تلقائياً. اكتب العنوان الظاهر في لوحة «ربط رصد». (شغّل مرصاد بـ RUN_LAN.bat)"
            }
        }
        ok.setOnClickListener {
            val a = MersadLink.parseAddress(addrIn.text.toString()) ?: run { res.text = "عنوان مرصاد غير صحيح"; return@setOnClickListener }
            val code = codeIn.text.toString().trim()
            if (code.length != 6) { res.text = "أدخل الرمز المكوّن من 6 أرقام"; return@setOnClickListener }
            ok.isEnabled = false; res.text = "جارٍ الربط..."
            if (!RasdService.running) startStream()
            thread {
                var waited = 0
                while ((!RasdService.running || RasdService.hub.jpeg == null || (prefs.h264 && !RasdService.rtspReady)) && waited < 15000) { Thread.sleep(300); waited += 300 }
                val r = if (!RasdService.running || RasdService.hub.jpeg == null) null else {
                    if (!MersadLink.hello(a.first, a.second)) null.also { runOnUiThread { res.text = "العنوان لا يخص مرصاد أو لا يمكن الوصول إليه" } }
                    else MersadLink.pair(a.first, a.second, code, prefs.deviceName, RasdService.port, prefs.token, if (RasdService.h264Mode && RasdService.rtspReady) RasdService.rtspPort else 0)
                }
                runOnUiThread {
                    ok.isEnabled = true
                    when {
                        r == null && res.text == "جارٍ الربط..." -> res.text = "تعذّر تشغيل الكاميرا. تأكد من الإذن ثم أعد المحاولة."
                        r == null -> {}
                        r.ok -> { prefs.mersadAddr = "${a.first}:${a.second}"; RasdService.applyBridge(this); res.setTextColor(Color.parseColor("#0B8F63")); res.text = "تم الربط ✓ ظهرت الكاميرا ${r.cam} في مرصاد" }
                        else -> { res.setTextColor(Color.parseColor("#C0283A")); res.text = r.message }
                    }
                }
            }
        }
    }
}
