# Repository cleanup notes (audit 2026-12-02)

Suggestions only. Nothing in this file deletes or closes anything; every
action below is the maintainer's call.

## Pull requests

10 open PRs, all authored by alinon9, none targeting `main` directly. They
form stacked chains (each PR is based on another feature branch):

- #15 feat(ALPR): live per-camera detection diagnostics -> fix/plate-eval-bbox-groundtruth-20261126
- #14 fix(ALPR): read JSON plate_bbox_xywh in benchmark evaluation -> fix/align-windows-acl-sources-20261125
- #13 fix(security): align Windows HMAC ACL implementation -> feat/native-windows-desktop-20261125
- #12 feat(desktop): native Windows desktop app -> feat/unified-camera-connectivity-20261124
- #11 feat(camera): unified phone/USB/CCTV connection flow -> feat/desktop-camera-alpr-20261123
- #9 fix: bundle SciPy correctly, frozen Windows runtime -> security/release-closure-aud006-20261122
- #7 [Draft] security closure AUD-006, CSP, TLS, release gates -> security/batch2-server-hardening-20261120
- #5 [Draft] Batch 2 server security hardening -> fix/mersad-preview-0.2-release-hardening
- #4 [Draft] Batch 2 AUD-009 LAN + AUD-010 Telegram security -> fix/mersad-preview-0.2-release-hardening
- #2 [Draft] Batch 1 critical security hardening -> fix/preview-0.1-ci-windows-final-20261110

Suggested handling:

1. Decide per chain, oldest first: the security chain (#2 -> #4/#5 -> #7 -> #9)
   contains server hardening (CSP, TLS, Telegram/LAN fixes) that `main` still
   lacks. If that work is superseded by the FIXED_5 zip on `main`, close the
   PRs with a note; if not, retarget the base of the oldest one to `main` and
   merge in order.
2. The desktop/camera chain (#11 -> #12 -> #13 -> #14 -> #15) is preview-0.1
   era feature work. Same decision: superseded -> close with a note; still
   wanted -> retarget and rebase.
3. Drafts that will not be finished are better closed than left open: open
   drafts hide the real state of the project from anyone reviewing it.

## Branches

~39 remote branches exist. Many mirror the PR chains above
(feat/*, fix/*, security/*, preview staging). Once the PR decisions are made,
the branches belonging to closed/merged PRs can be deleted from the PR page
("Delete branch" button). Kept untouched here.

## Other findings

- `MERSAD_AI/.github/workflows/windows-build.yml` is inert: GitHub only runs
  workflows from the repository-root `.github/workflows/`. A workflow file
  inside the packaged app directory never executes. Keep it as documentation
  or remove it; it has no effect either way.
- LAN mode serves the dashboard token over plain HTTP. This is already
  documented as a warning in the code. Recommendation: treat LAN mode as
  trusted-network-only, or put the server behind TLS before exposing it.
- The release process shipped source only inside `MERSAD_AI_FIXED_5.zip` on
  `main`, which made every change invisible to `git diff` and review. This
  branch extracts the sources into the tree; going forward, edit files in
  `MERSAD_AI/` directly and retire the zip-based release flow.

---

# ملاحظات تنظيف المستودع (تدقيق 2026-12-02)

اقتراحات فقط، ولم يُحذف أو يُغلق أي شيء.

- توجد 10 طلبات دمج (PR) مفتوحة كلها مترابطة فوق بعضها ولا يستهدف أيٌّ منها
  main مباشرة. القرار المقترح: إما إغلاقها كمتجاوَزة لأن نسخة FIXED_5 على main
  تتضمن معظمها، أو إعادة توجيه أقدمها نحو main ودمجها بالترتيب. سلسلة الأمان
  (#2/#4/#5/#7/#9) تحتوي تحصينات خادم غير موجودة في main.
- توجد نحو 39 فرعاً بعيداً؛ بعد حسم مصير طلبات الدمج تُحذف فروعها من زر
  "Delete branch" في صفحة كل PR.
- ملف workflow داخل MERSAD_AI/.github لا يعمل أصلاً (GitHub يشغّل فقط ما هو في
  جذر المستودع).
- وضع LAN يمرّر رمز الدخول عبر HTTP غير مشفّر — موثّق كتحذير؛ يُنصح بتشغيله
  على شبكة موثوقة فقط أو خلف TLS.
- سير الإصدار السابق (الكود داخل zip فقط) كان يخفي كل تعديل عن المراجعة؛ هذا
  الفرع يستخرج السورس إلى ملفات حقيقية ويُنصح بإيقاف أسلوب الـ zip.
