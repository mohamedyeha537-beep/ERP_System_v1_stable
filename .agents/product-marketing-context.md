# Product Marketing Context

*Last updated: 2026-08-30*
*Source: repo docs (`docs/roof-pos-marketing-features-ar.md`, README) + code inventory. Gaps marked TODO — do not invent.*

## Product Overview
**One-liner:** منظومة تشغيل متكاملة (POS + مطعم/كافيه + فندق صغير) تربط الطلب، المطبخ، الدفع، المخزون، الخزائن، والولاء في مكان واحد.
**What it does:** إدارة نقطة البيع والطاولات والتوصيل، شاشة مطبخ، مخزون وتكلفة، خزائن ومدفوعات، فندق/غرف، موارد بشرية، تقارير، وتواصل واتساب/ويب حسب التفعيل.
**Product category:** Restaurant / hospitality POS + light ERP
**Product type:** On-prem / self-hosted web application (FastAPI); SaaS packaging is roadmap/TODO
**Business model:** TODO (license / subscription / per-site / support contract — not stated as final in code)

## Target Audience
**Target companies:** مطاعم، كافيهات، فنادق صغيرة / عمليات ضيافة تحتاج رقابة تشغيلية ومالية
**Decision-makers:** TODO (مالك، مدير تشغيل، مدير مالي — أكد)
**Primary use case:** تشغيل يومي للكاشير/الصالة/المطبخ مع رقابة نقد ومخزون وصلاحيات
**Jobs to be done:**
- إتمام الطلبات بسرعة مع تقليل أخطاء الكاشير↔المطبخ↔المخزون
- رقابة النقد والخزائن والصلاحيات
- رؤية تقارير وتشغيل فندقي/ولاء عند الحاجة
**Scenarios:**
- صالة طاولات + KDS + فاتورة مقسمة
- توصيل / استلام + بيانات عميل + ولاء
- استقبال فندقي / تسوية غرفة (حسب تفعيل الوحدة)

## Personas
| Persona | Cares about | Challenge | Value we promise |
|---------|-------------|-----------|------------------|
| كاشير / موظف صالة | سرعة ووضوح الشاشة | أخطاء طلب/دفع | شاشة بيع سريعة وطاولات متعددة |
| مدير تشغيل | تدفق الطلبات والمطبخ | اختناقات وأخطاء | KDS وحالات طلب وتتبع |
| مالك / مدير | رقابة وربح | تسريب نقد/مخزون | خزائن، صلاحيات، تقارير |
| TODO مالية/محاسبة | قيود وتسويات | TODO | GL/ذمم حسب التفعيل — أكد الرسائل |

## Problems & Pain Points
**Core problem:** تشتت التشغيل بين كاشير ومطبخ ومخزون وخزينة بدون مصدر حقيقة واحد
**Why alternatives fall short:**
- أنظمة كاشير فقط بدون ربط مخزون/خزينة/فندق
- جداول Excel يدوية بلا صلاحيات وتدقيق
- TODO: مقارنة منافسين محددين بأسماء
**Cost of the problem:** أخطاء طلب، فروقات نقد، ضعف تتبع تكلفة — كيفي من الوثيقة التسويقية؛ أرقام TODO
**Emotional weight:** قلق الرقابة، ضغط السرعة في الوردية

## Competitive Landscape
**Direct:** TODO — أسماء منافسين محليين/إقليميين
**Secondary:** POS سحابي عام للمطاعم فقط — قد ينقصه تخصيص الخزائن/الفندق المحلي
**Indirect:** دفاتر + Excel + طابعات منفصلة بدون تكامل

## Differentiation
**Key differentiators (from product docs — validate in sales):**
- ربط دورة كاملة: طلب → مطبخ → دفع → مخزون → خزائن → ولاء/واتساب
- دعم فندق صغير مع POS في نفس المنظومة
- صلاحيات ورقابة مالية موجّهة للتشغيل المحلي
**How we do it differently:** تطبيق ويب واحد متعدد الوحدات بدل أدوات متفرقة
**Why that's better:** مصدر بيانات موحّد وتقليل العمل اليدوي بين الأقسام
**Why customers choose us:** TODO (شهادات/صفقات حقيقية)

## Objections
| Objection | Response |
|-----------|----------|
| هل هو سحابي جاهز؟ | حالياً نشر ذاتي/سيرفر؛ SaaS متعدد المستأجرين في الوثائق كمسار — TODO توضيح العرض التجاري |
| هل يناسب سلسلة كبيرة؟ | مصمّم بقوة للتشغيل المحلي/المتوسط؛ تعدد الفروع/SaaS TODO |
| ماذا عن الدعم والتدريب؟ | TODO |

**Anti-persona:** TODO (مثلاً من يحتاج فقط متجر إلكتروني بدون تشغيل مطعم)

## Switching Dynamics
**Push:** أخطاء تشغيل، ضعف رقابة نقد، أنظمة غير مترابطة
**Pull:** شاشة عربية/RTL، تكامل مطبخ ومخزون وخزينة
**Habit:** الاعتياد على كاشير قديم + Excel
**Anxiety:** ترحيل البيانات، تدريب الطاقم، توقف الوردية أثناء الانتقال — TODO خطة onboarding

## Customer Language
**How they describe the problem:**
- "فروقات درج" / "الطلب يوصل غلط للمطبخ" — مفترض من سياق المنتج؛ أكّد بكلمات عملاء حقيقية
**How they describe us:**
- "نظام تشغيل مطعم وفندق" / "ROOF POS" — من وثائق المشروع
**Words to use:** نقطة بيع، خزائن، شاشة مطبخ، طاولات، ولاء، صلاحيات، تقارير
**Words to avoid:** وعود SaaS/AI غير مفعّلة في النشر الحالي بدون توضيح
**Glossary:**
| Term | Meaning |
|------|---------|
| POS | نقطة البيع |
| KDS | شاشة المطبخ |
| Treasury / خزينة | إدارة نقد/محافظ وتحويلات العهد |
| Folio | حساب إقامة الغرفة (فندق) |

## Brand Voice
**Tone:** عملي، مباشر، عربي واضح (الوثيقة التسويقية بالعربية)
**Style:** يشرح قيمة تشغيلية لا شعارات تقنية مفرطة
**Personality:** موثوق، تشغيلي، مركّز على الرقابة والسرعة
**TODO:** دليل صوت العلامة الرسمي إن وُجد خارج المستودع

## Proof Points
**Metrics:** TODO
**Customers:** TODO (لا تذكر أسماء دون موافقة)
**Testimonials:** TODO
**Value themes:**
| Theme | Proof |
|-------|-------|
| تقليل أخطاء التشغيل | قدرات POS+KDS+مخزون في المنتج |
| رقابة مالية | خزائن/صلاحيات/تقارير — أرقام ميدانية TODO |
| ضيافة + مطعم | وحدات فندق في الكود والوثائق |

## Goals
**Business goal:** TODO (مبيعات مواقع؟ اشتراكات؟)
**Conversion action:** TODO (تجربة، عرض سعر، تثبيت عند العميل)
**Current metrics:** TODO

## Repo notes for marketing skills
- Prefer Arabic copy aligned with `docs/roof-pos-marketing-features-ar.md`
- Do **not** launch live ads/campaigns or change production SEO without explicit user approval
- Technical constraints for landing/SEO work live in the FastAPI+Jinja app (`modules/seo`, `modules/web_marketing`) — verify routes before promising pages
