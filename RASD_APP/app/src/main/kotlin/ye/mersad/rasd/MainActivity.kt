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

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        prefs = Prefs(this)
        val root = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(16), dp(18), dp(16), dp(24)); layoutDirection = View.LAYOUT_DIRECTION_RTL }
        // header
        root.addView(tv("رصد", 30f, TX, true))
        root.addView(tv("يحوّل جوالك إلى كاميرا شبكة لبرنامج مرصاد", 13f, MU))
        // preview
        preview = ImageView(this).apply { scaleType = ImageView.ScaleType.FIT_CENTER; setBackgroundColor(Color.BLACK); layoutParams = LinearLayout.LayoutParams(-1, dp(220)) }
        status = tv("البث متوقف", 13f, MU).apply { setPadding(0, dp(10), 0, 0) }
        root.addView(card(FrameLayout(this).apply { addView(preview) ; clipToOutline = true; background = bg(Color.BLACK, 10) }, status))
        toggle = btn("تشغيل البث", true) { toggleStream() }
        root.addView(gap(12)); root.addView(toggle)
        // address
        addr = tv("—", 15f, SIG, true).apply { typeface = Typeface.MONOSPACE; layoutDirection = View.LAYOUT_DIRECTION_LTR; textAlignment = View.TEXT_ALIGNMENT_VIEW_START; setTextIsSelectable(true) }
        tokenInfo = tv("", 12f, MU)
        val copy = btn("نسخ رابط البث", false) { copyUrl() }
        root.addView(card(tv("عنوان البث", 12f, MU), addr, tokenInfo, gap(8), copy))
        // link
        root.addView(gap(12)); root.addView(btn("ربط مرصاد", true) { showLinkDialog() })
        // settings
        root.addView(card(tv("إعدادات البث", 14f, TX, true), gap(6),
            labeled("الدقة", spinner(Prefs.RES.map { it.first }, prefs.resIndex) { prefs.resIndex = it; restartIfRunning() }),
            labeled("الإطارات في الثانية", spinner(Prefs.FPS.map { "$it" }, prefs.fpsIndex) { prefs.fpsIndex = it; restartIfRunning() }),
            labeled("الكاميرا", spinner(listOf("الخلفية", "الأمامية"), if (prefs.front) 1 else 0) { prefs.front = it == 1; restartIfRunning() }),
            tv("الإعدادات الافتراضية (1280×720، 12 إطار) مناسبة لقراءة اللوحات في مرصاد. ثبّت الجوال وأبقِه على الشاحن.", 12f, MU).apply { setPadding(0, dp(8), 0, 0) }))
        setContentView(ScrollView(this).apply { setBackgroundColor(INK); isFillViewport = true; addView(root); layoutDirection = View.LAYOUT_DIRECTION_RTL })
        ui.post(object : Runnable { override fun run() { refresh(); ui.postDelayed(this, 250) } })
    }

    private fun labeled(label: String, s: View) = LinearLayout(this).apply {
        orientation = LinearLayout.HORIZONTAL; gravity = Gravity.CENTER_VERTICAL
        addView(tv(label, 13f, MU).apply { layoutParams = LinearLayout.LayoutParams(0, -2, 1f) })
        addView(s.apply { layoutParams = LinearLayout.LayoutParams(0, -2, 1.6f) })
    }
    private fun spinner(items: List<String>, sel: Int, onSel: (Int) -> Unit) = Spinner(this).apply {
        adapter = object : ArrayAdapter<String>(this@MainActivity, android.R.layout.simple_spinner_dropdown_item, items) {
            override fun getView(p: Int, v: View?, g: ViewGroup): View = (super.getView(p, v, g) as TextView).apply { setTextColor(TX) }
            override fun getDropDownView(p: Int, v: View?, g: ViewGroup): View = (super.getDropDownView(p, v, g) as TextView).apply { setTextColor(Color.BLACK) }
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
        status.text = when {
            on && RasdService.hub.jpeg != null -> "البث يعمل · ${RasdService.hub.width}×${RasdService.hub.height}"
            on -> "جارٍ فتح الكاميرا..."
            err != null -> err
            else -> "البث متوقف"
        }
        status.setTextColor(if (on) GRN else if (err != null) RED else MU)
        val u = streamUrl(false)
        addr.text = if (u == null) "لا يوجد اتصال بالواي فاي" else u
        tokenInfo.text = if (on) "الرابط محمي برمز سري. استخدم «نسخ رابط البث» أو «ربط مرصاد»." else "شغّل البث ليظهر العنوان الفعلي."
        if (on && (tick++ % 3 == 0)) RasdService.hub.jpeg?.let { j ->
            val o = BitmapFactory.Options().apply { inSampleSize = 2 }
            BitmapFactory.decodeByteArray(j, 0, j.size, o)?.let { preview.setImageBitmap(it) }
        }
        if (!on) { tick = 0 }
    }

    // ---------- «ربط مرصاد» ----------
    private fun showLinkDialog() {
        val lay = LinearLayout(this).apply { orientation = LinearLayout.VERTICAL; setPadding(dp(20), dp(16), dp(20), dp(4)); layoutDirection = View.LAYOUT_DIRECTION_RTL }
        val st = tv("افتح مرصاد على الكمبيوتر ← «ربط رصد» ← «بدء الاقتران»، ثم أدخل الرمز هنا.", 13f, Color.DKGRAY)
        val addrIn = EditText(this).apply { hint = "عنوان مرصاد، مثال 192.168.1.5:8000"; setText(prefs.mersadAddr); inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI; layoutDirection = View.LAYOUT_DIRECTION_LTR; textAlignment = View.TEXT_ALIGNMENT_VIEW_START }
        val codeIn = EditText(this).apply { hint = "رمز الاقتران (6 أرقام)"; inputType = InputType.TYPE_CLASS_NUMBER; filters = arrayOf(android.text.InputFilter.LengthFilter(6)); textSize = 22f; gravity = Gravity.CENTER; layoutDirection = View.LAYOUT_DIRECTION_LTR }
        val res = tv("", 13f, Color.DKGRAY).apply { setPadding(0, dp(8), 0, 0) }
        lay.addView(st); lay.addView(addrIn); lay.addView(codeIn); lay.addView(res)
        val dlg = AlertDialog.Builder(this).setTitle("ربط مرصاد").setView(lay)
            .setPositiveButton("ربط", null).setNegativeButton("إغلاق", null).create()
        dlg.show()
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
                while ((!RasdService.running || RasdService.hub.jpeg == null) && waited < 12000) { Thread.sleep(300); waited += 300 }
                val r = if (!RasdService.running || RasdService.hub.jpeg == null) null else {
                    if (!MersadLink.hello(a.first, a.second)) null.also { runOnUiThread { res.text = "العنوان لا يخص مرصاد أو لا يمكن الوصول إليه" } }
                    else MersadLink.pair(a.first, a.second, code, prefs.deviceName, RasdService.port, prefs.token)
                }
                runOnUiThread {
                    ok.isEnabled = true
                    when {
                        r == null && res.text == "جارٍ الربط..." -> res.text = "تعذّر تشغيل الكاميرا. تأكد من الإذن ثم أعد المحاولة."
                        r == null -> {}
                        r.ok -> { prefs.mersadAddr = "${a.first}:${a.second}"; res.setTextColor(Color.parseColor("#0B8F63")); res.text = "تم الربط ✓ ظهرت الكاميرا ${r.cam} في مرصاد" }
                        else -> { res.setTextColor(Color.parseColor("#C0283A")); res.text = r.message }
                    }
                }
            }
        }
    }
}
