#!/usr/bin/env python3
"""Produce the complete Turkish final report and its Markdown source.

Install the optional report dependency first: ``python -m pip install -e .[report]``.
"""

from __future__ import annotations

import os
from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_LEFT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (
    KeepTogether,
    PageBreak,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from reportlab.platypus import Image as ReportImage


ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"
PDF_PATH = DOCS / "IHA_Pilot_Asistani_Final_Rapor.pdf"
MARKDOWN_PATH = DOCS / "PROJE_DURUM_VE_OZGUNLUK_RAPORU.md"
SAMPLES = ROOT / "evidence" / "ui_samples"


def _find_font(env_name: str, candidates: tuple[str, ...]) -> Path:
    configured = os.getenv(env_name)
    paths = ((configured,) if configured else ()) + candidates
    for raw_path in paths:
        candidate = Path(raw_path).expanduser()
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"Türkçe karakter destekli rapor fontu bulunamadı. {env_name} ortam "
        "değişkeniyle bir TTF font yolu verin."
    )


REGULAR_FONT = _find_font(
    "IHA_REPORT_REGULAR_FONT",
    (
        "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "C:/Windows/Fonts/arial.ttf",
    ),
)
BOLD_FONT = _find_font(
    "IHA_REPORT_BOLD_FONT",
    (
        "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "C:/Windows/Fonts/arialbd.ttf",
    ),
)


def _register_fonts() -> None:
    pdfmetrics.registerFont(TTFont("ReportUnicode", str(REGULAR_FONT)))
    pdfmetrics.registerFont(TTFont("ReportBold", str(BOLD_FONT)))


def _styles() -> dict[str, ParagraphStyle]:
    base = getSampleStyleSheet()
    return {
        "cover_tag": ParagraphStyle(
            "cover_tag", parent=base["Normal"], fontName="ReportBold", fontSize=11,
            leading=14, textColor=colors.HexColor("#176A75"), alignment=TA_CENTER, spaceAfter=12,
        ),
        "cover_title": ParagraphStyle(
            "cover_title", parent=base["Title"], fontName="ReportBold", fontSize=25,
            leading=31, textColor=colors.HexColor("#172533"), alignment=TA_CENTER, spaceAfter=16,
        ),
        "cover_subtitle": ParagraphStyle(
            "cover_subtitle", parent=base["Normal"], fontName="ReportUnicode", fontSize=11.3,
            leading=17, textColor=colors.HexColor("#465567"), alignment=TA_CENTER, spaceAfter=16,
        ),
        "h1": ParagraphStyle(
            "h1", parent=base["Heading1"], fontName="ReportBold", fontSize=16.5,
            leading=21, textColor=colors.HexColor("#172533"), spaceBefore=13, spaceAfter=6,
        ),
        "h2": ParagraphStyle(
            "h2", parent=base["Heading2"], fontName="ReportBold", fontSize=11.8,
            leading=15.2, textColor=colors.HexColor("#176A75"), spaceBefore=8, spaceAfter=3,
        ),
        "body": ParagraphStyle(
            "body", parent=base["BodyText"], fontName="ReportUnicode", fontSize=9.2,
            leading=13.1, textColor=colors.HexColor("#263746"), spaceAfter=4.4,
        ),
        "bullet": ParagraphStyle(
            "bullet", parent=base["BodyText"], fontName="ReportUnicode", fontSize=8.95,
            leading=12.4, textColor=colors.HexColor("#263746"), leftIndent=10, firstLineIndent=-8, spaceAfter=1.5,
        ),
        "caption": ParagraphStyle(
            "caption", parent=base["Normal"], fontName="ReportUnicode", fontSize=8.05,
            leading=10.6, textColor=colors.HexColor("#566574"), alignment=TA_LEFT, spaceBefore=3, spaceAfter=7,
        ),
        "table": ParagraphStyle(
            "table", parent=base["Normal"], fontName="ReportUnicode", fontSize=7.85,
            leading=10.1, textColor=colors.HexColor("#263746"),
        ),
        "table_head": ParagraphStyle(
            "table_head", parent=base["Normal"], fontName="ReportBold", fontSize=7.85,
            leading=10.1, textColor=colors.white,
        ),
        "small": ParagraphStyle(
            "small", parent=base["BodyText"], fontName="ReportUnicode", fontSize=8.35,
            leading=11.25, textColor=colors.HexColor("#263746"), spaceAfter=3,
        ),
    }


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(text, style)


def _bullets(items: list[str], styles: dict[str, ParagraphStyle]) -> list[Paragraph]:
    return [_p(f"• {item}", styles["bullet"]) for item in items]


def _table(rows: list[list[str]], widths: list[float], styles: dict[str, ParagraphStyle]) -> Table:
    content = []
    for index, row in enumerate(rows):
        style = styles["table_head"] if index == 0 else styles["table"]
        content.append([_p(cell, style) for cell in row])
    table = Table(content, colWidths=widths, repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#176A75")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("GRID", (0, 0), (-1, -1), 0.3, colors.HexColor("#C8D2D8")),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BACKGROUND", (0, 1), (-1, -1), colors.HexColor("#F5F8F8")),
        ("LEFTPADDING", (0, 0), (-1, -1), 5),
        ("RIGHTPADDING", (0, 0), (-1, -1), 5),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    return table


def _section(title: str, text: str, styles: dict[str, ParagraphStyle], bullets: list[str] | None = None) -> KeepTogether:
    block: list[object] = [_p(title, styles["h2"]), _p(text, styles["body"])]
    if bullets:
        block.extend(_bullets(bullets, styles))
    return KeepTogether(block)


def _visual(title: str, filename: str, caption: str, styles: dict[str, ParagraphStyle]) -> KeepTogether:
    path = SAMPLES / filename
    if not path.is_file():
        raise FileNotFoundError(f"Rapor görseli bulunamadı: {path}")
    image = ReportImage(str(path), width=16.9 * cm, height=9.51 * cm)
    return KeepTogether([_p(title, styles["h2"]), image, _p(caption, styles["caption"])])


def _markdown_source() -> str:
    return """# İHA Pilot Asistanı Proje Durumu ve Özgün Katkılar Raporu

## 1. Yönetici Özeti

İHA Pilot Asistanı, Qwen Cloud ile Türkçe doğal dil komutlarını görev planına çeviren; tekil İHA, grup, alt takım ve üst ekip görevlerini aynı operasyon state’i üzerinde yürüten Python uygulamasıdır. Uygulama, modelin doğal dildeki esnekliğini deterministik aktör kapsamı, güvenlik, rota, enerji, arıza ve transaction kurallarıyla doğrular. Güncel doğrulama setinde 248/248 Python testi, 600/600 rule backend, 600/600 Qwen backend, 600/600 rule UI ve 600/600 Qwen UI sonucu alınmıştır.

## 2. Temel İstenen Kapsam

- Python, FastAPI, CLI ve vanilla JavaScript web arayüzü
- 2B/3B operasyon sahası ve telemetri
- Doğal dil komutu, kalkış, iniş, eve dönüş, hedefe gitme
- Güvenlik sözleşmesi, loglama, test ve teknik raporlama

## 3. Uygulanan Özgün Katkılar

1. Actor Scope Contract: açık İHA, aktif grup, alt takım ve üst ekip kapsamının kesin öncelik kuralları.
2. Parametre tabanlı aktör seçimi: batarya, ağ, sensör, hız, risk, güven, iş yükü, yakınlık ve payload ile seçim.
3. Görev DSL’i ve dependency graph: aktör, hedef, rota, hız, payload, ön koşul, hata ve rollback politikası.
4. Preview, confirmation, bağlam hash’i, görev sertifikası ve replay.
5. Bina/engel, standoff, hassas tampon, güvenli irtifa ve rota onarımı.
6. Konum, irtifa, payload ve dönüş rotasına dayalı dinamik enerji marjı; İHA’ya özel dönüş pedleri.
7. Lider/koordinatör devri, batarya krizi, motor/GPS/sensör/payload/iletişim arızası yönetimi.
8. Hiyerarşik ekipler, bağımsız İHA ayrılması, yeniden katılma ve formasyon korunumu.
9. Boid ilkeleri ve sekiz farklı formasyon.
10. Kamera, fotoğraf, video, termal, gimbal, haritalama, röle, kargo, tarım ve inceleme payload görevleri.
11. Qwen Cloud doğrudan tekli/çoklu aktör ataması ve deterministik guard.
12. Prompt Failure Observatory; 600 satırlık backend ve gerçek UI oracle koşuları.

## 4. Doğrulama Özeti

| Koşu | Sonuç |
|---|---:|
| pytest | 248/248 |
| Standart / aktör seçici | 67/67 · 80/80 |
| Stres / audit edge | 330/330 · 150/150 |
| Prompt / arıza / reliability / fidelity | 10/10 · 6/6 · 5/5 · 3/3 |
| 600 Excel backend | Rule 600/600 · Qwen 600/600 |
| 600 Excel gerçek UI | Rule 600/600 · Qwen 600/600 |
| Operasyon paneli smoke | 10/10 |

## 5. Teslim İçeriği

Teslim paketi; kaynak kod, testler, yapılandırma, Qwen ayarları, güncel PDF, sıfırdan kurulum kılavuzu, doğrulama belgeleri, 600 satırlık kanıtlar ve gerçek kullanıcı arayüzünden kaydedilmiş görev kapsamı video setini içerir.
"""


def main() -> None:
    _register_fonts()
    styles = _styles()
    DOCS.mkdir(exist_ok=True)
    MARKDOWN_PATH.write_text(_markdown_source(), encoding="utf-8")

    document = SimpleDocTemplate(
        str(PDF_PATH), pagesize=A4,
        leftMargin=1.48 * cm, rightMargin=1.48 * cm,
        topMargin=1.32 * cm, bottomMargin=1.28 * cm,
        title="İHA Pilot Asistanı Proje Durumu ve Özgün Katkılar Raporu",
        author="İHA Pilot Asistanı Proje Ekibi",
    )
    story: list[object] = []

    story.extend([
        Spacer(1, 2.1 * cm),
        _p("GÜNCEL PROJE RAPORU", styles["cover_tag"]),
        _p("İHA Pilot Asistanı<br/>Proje Durumu ve Özgün Katkılar Raporu", styles["cover_title"]),
        _p(
            "Doğal dil komutu, görev güvenliği, çok aktörlü sürü koordinasyonu, arıza dayanıklılığı ve 2B/3B operasyon görünürlüğünü aynı çalışma akışında birleştiren uygulamanın kapsamlı güncel raporu.",
            styles["cover_subtitle"],
        ),
        _table([
            ["Alan", "Güncel durum"],
            ["Uygulama", "Python, FastAPI, vanilla JavaScript ve yerel Three.js saha görselleştirmesi"],
            ["Doğal dil", "Qwen Cloud, yedek bulut model zinciri ve deterministik görev guard’ı"],
            ["Operasyon", "Tekil İHA, grup, alt takım, üst ekip, lider, koordinatör ve bağımsız görev"],
            ["Doğrulama", "248 pytest; 600/600 rule ve Qwen backend/UI Excel koşuları"],
            ["Teslim", "Kurulum kılavuzu, güncel kanıtlar ve gerçek ana arayüzden görev kapsamı video seti"],
        ], [3.55 * cm, 12.9 * cm], styles),
        Spacer(1, 0.45 * cm),
        _p("20 Temmuz 2026", styles["cover_subtitle"]),
        PageBreak(),
    ])

    story.extend([
        _p("1. Yönetici Özeti", styles["h1"]),
        _p(
            "İHA Pilot Asistanı, Türkçe kullanıcı cümlelerini görev planına dönüştüren ve bu planı aktör kapsamı, rota, bina/engel, hassas alan, batarya, arıza, payload ve grup hiyerarşisi kurallarıyla denetleyen bir operasyon uygulamasıdır. Karar yalnız backend’de kalmaz: telemetri, karar, kriz, ekip, sertifika, görev grafiği ve batarya panelleri ile 2B/3B saha aynı görev state’ini eşzamanlı gösterir.",
            styles["body"],
        ),
        _table([
            ["Başlık", "Mevcut çalışma biçimi"],
            ["Komut zinciri", "Türkçe komut → Qwen Cloud / kural ayrıştırma → görev DSL’i → deterministik guard → simülasyon ve UI"],
            ["Görev kararı", "accepted, rejected, clarification_needed veya needs_confirmation"],
            ["State disiplini", "Preview, red, belirsizlik ve onay bekleyen görevler kalıcı state’i değiştirmez"],
            ["Çok aktör", "Açık İHA, seçili geçici grup, kayıtlı alt takım ve üst ekip kapsamı birbirinden ayrıdır"],
            ["Kanıt", "Testler, senaryo setleri, Excel oracle’ları, UI canvas kontrolleri, sertifikalar, replay ve video"],
        ], [3.5 * cm, 12.95 * cm], styles),
        _p("2. Temel İstenen Kapsam", styles["h1"]),
        *_bullets([
            "Python 3.12 ile çalışan FastAPI uygulaması, CLI ve web arayüzü.",
            "Deterministik 2B state ve Three.js ile temsil edilen 3B operasyon sahası.",
            "Telemetri, kalkış, iniş, eve dönüş, hedefe gitme ve çok adımlı görev yürütme.",
            "Doğal dil komutu, güvenlik değerlendirmesi, log, test ve teknik doğrulama altyapısı.",
        ], styles),
        _p("3. Mimari ve Uçtan Uca İş Akışı", styles["h1"]),
        _p(
            "Uygulama, model yanıtını doğrudan uçuş komutu saymaz. Her istek önce bağlamla birlikte yorumlanır, sonra görev DSL’ine bağlanır ve belirleyici kontrol katmanından geçirilir. Böylece modelin önerdiği aktör, hedef veya rota; kullanıcı seçimi, grup üyeliği, İHA sağlığı, batarya marjı, sözleşme, geometri ve görev bağımlılıklarıyla yeniden doğrulanır.",
            styles["body"],
        ),
        _table([
            ["Aşama", "Sorumluluk", "Üretilen kanıt"],
            ["1. Bağlam", "Seçili İHA’lar, aktif ekip, hiyerarşi, telemetri, hedef kayıtları ve sözleşme yüklenir.", "Actor scope ve world/contract bağlamı"],
            ["2. Ayrıştırma", "Qwen Cloud veya kural ayrıştırıcı; intent, aktör, hedef, hız, payload ve rota politikasını çıkarır.", "CommandIntent"],
            ["3. DSL", "Komut, bağımlı görev adımlarına; ön koşul, yürütme, hata ve rollback politikasına ayrılır.", "Mission DSL / görev grafiği"],
            ["4. Guard", "Kapsam, seçili İHA, güvenlik, batarya, arıza, engel, hassas alan ve plan tutarlılığı denetlenir.", "SafetyDecision ve actor scope"],
            ["5. Yürütme", "Plan transaction olarak uygulanır veya onay bağlamına alınır.", "Telemetry / swarm / payload state"],
            ["6. İzlenebilirlik", "Karar, sertifika, replay, log, 2B/3B rota ve paneller güncellenir.", "Certificate, replay ve UI kanıtı"],
        ], [2.3 * cm, 9.1 * cm, 5.05 * cm], styles),
    ])

    story.extend([
        _p("4. Doğal Dil ve Qwen Cloud Katmanı", styles["h1"]),
        _section(
            "4.1 Qwen Cloud çalışma modeli",
            "Normal uygulama modu Qwen Cloud’dur. Birincil model qwen3.7-plus olarak ayarlanmıştır; erişim veya yanıt sorunu olursa tanımlı qwen3.7-max, qwen3.6-plus, qwen3.6-flash, qwen3.5-plus, qwen3.5-flash, qwen-plus ve qwen-flash zinciri sırayla denenir. API anahtarı yalnız .env içinde tutulur. Kural ayrıştırıcı, kullanıcı uygulamasının varsayılanı değil; tekrarlanabilir değerlendirme ve fallback doğrulaması için korunur.",
            styles,
        ),
        _section(
            "4.2 Esnek Türkçe komutlar ve bağlam",
            "Ayrıştırma; yazım hatalı, göreli, çok adımlı, niteleyici ve koşullu ifadeleri destekler. ‘Sağa 40 metre’, ‘binalara çarpmayacak kadar yüksel’, ‘yasaklı alan varsa çevresinden geç’, ‘şarjı en yüksek’, ‘kameralı olan’, ‘liderin arkasındaki ikinci İHA’ gibi ifadeler ya belirli görev alanına ya da güvenli netleştirme sonucuna bağlanır. Sayısal irtifa veya mesafe değeri, aktör kimliği biçiminde yazılmadıkça İHA adı olarak yorumlanmaz.",
            styles,
        ),
        _section(
            "4.3 Qwen’in doğrudan aktör ataması ile deterministik sınır",
            "Qwen, salt-okunur filo envanterinden hedefe uygun tek veya çoklu bağımsız İHA önerebilir. Ancak model tarafından gelen kimlikler doğrudan uygulanmaz: açıkça yazılmış İHA adı, kullanıcı seçimi, grup bağlamı, İHA sağlığı, batarya, payload uygunluğu, rota ve sözleşme kuralları doğrulanır. Model olmayan ya da kapsam dışı bir İHA önerirse sistem aktör üretmez; netleştirme veya güvenli red üretir.",
            styles,
            [
                "Qwen çoklu atama örneği: ‘Uygun iki farklı İHA’yı bağımsız görevlendir: biri Kuzey Depoya, diğeri Trafo Merkezine gitsin.’",
                "Canlı doğrulama: yalnız IHA-03 Kuzey Depoya, yalnız IHA-09 Trafo Merkezine yönlendi; diğer üyeler ve ana lider değişmedi.",
                "Açık İHA adı her zaman descriptor ve model önerisinden önceliklidir.",
            ],
        ),
        _section(
            "4.4 Parametre tabanlı aktör seçimi",
            "Kullanıcı İHA adı vermeden en yüksek batarya, en iyi ağ, geniş sensör, en hızlı, düşük riskli, yüksek güvenli, boşta, hedefe en yakın veya belirli payload yeteneğinde İHA isteyebilir. Aday havuzu önce açık filo/ekip bağlamı ile sınırlandırılır; skor, adaylar ve seçilme gerekçesi actor scope içinde taşınır ve karar panelinde gösterilir.",
            styles,
            [
                "Enerji: batarya, şarj, pil, menzil, en uzun uçabilecek.",
                "Bağlantı ve algı: ağ, mesh, sinyal, sensör menzili, keşif kabiliyeti.",
                "Operasyon: hız, risk, güven, iş yükü, hedefe yakınlık ve payload kabiliyeti.",
            ],
        ),
    ])

    story.extend([
        _p("5. Actor Scope Contract ve Bağımsız Hareket", styles["h1"]),
        _p(
            "Actor Scope Contract, ‘komutu kim alacak’ sorusunu modelden bağımsız, görünür ve test edilebilir hale getirir. Her command sonucu kapsam kaynağını, açık/selected/affected aktörleri, ilgili grup/üst ekip, lider/koordinatör ve seçim kanıtını taşır. Böylece başka bir İHA’nın sessizce hareket etmesi test ve UI oracle’ı tarafından yakalanır.",
            styles["body"],
        ),
        _table([
            ["Öncelik", "Kural", "Beklenen davranış"],
            ["1", "Açık İHA adı", "Sadece adı geçen İHA/İHA’lar etkilenir; seçili değilse komut reddedilir."],
            ["2", "Açık alt takım", "Yalnız o alt takımın üyeleri ve kendi grup lideri bağlamı kullanılır."],
            ["3", "Açık üst ekip", "Komut alt takımlara kontrollü dağılır; alt takım liderleri korunur, koordinatör ayrı kalır."],
            ["4", "Aktif/kayıtlı grup", "Açık aktör yoksa aktif bağlamdaki üyeler aday olur."],
            ["5", "Geçici seçim", "Kayıtlı grup yoksa yalnız kullanıcının seçtiği kartlar etkilenir."],
            ["6", "Belirsiz bağlam", "Kapsam çıkarılamazsa tahmin edilmez; clarification_needed üretilir."],
        ], [1.0 * cm, 4.45 * cm, 10.95 * cm], styles),
        _section(
            "5.1 Tekil İHA’nın ekipten ayrılması",
            "Bir İHA, açık komutla kendi hedefi veya payload görevi için geçici ya da kalıcı olarak ekipten ayrılabilir. Ayrılma, diğer ekip üyelerinin rotasını, hedefini, payload’ını veya liderlik state’ini değiştirmez. Formasyon değişikliği bağımsız aktörü otomatik geri çağırmaz; açık yeniden katılma komutu veya geçerli ekip bağlamı gerekir.",
            styles,
        ),
        _section(
            "5.2 Referans aktör ve negatif kapsam",
            "‘Bravo değil Alfa gitsin’, ‘IHA-03’ü takip etsin ama IHA-03 hareket etmesin’, ‘liderin arkasındaki ikinci İHA’ gibi komutlarda referans ve etkilenen aktör ayrımı korunur. Referans verilen İHA’nın rota, payload veya liderlik state’i değiştirilmez. Çakışan açık İHA, grup ve üst ekip ifadelerinde sistem güvenli netleştirme ister.",
            styles,
        ),
    ])

    story.extend([
        _p("6. Görev DSL’i, Planlama ve Transaction", styles["h1"]),
        _p(
            "Doğal dil sonucu, uygulama içinde doğrudan fonksiyon çağrısına değil, makinece okunabilir görev DSL’ine çevrilir. DSL adımları actor_ids, hedef, rota, irtifa, hız, payload, zamanlama, ön koşul, başarı/başarısızlık politikası ve rollback bilgisini taşır. UI’daki Görev Grafiği paneli bu adımları preview sonrası projeksiyon, command sonrası yürütme durumu ile gösterir.",
            styles["body"],
        ),
        _table([
            ["DSL alanı", "İşlevi", "Örnek"],
            ["Actor", "Görevi yürütecek tekil İHA veya kapsamı tanımlar.", "IHA-03, Keşif Takımı, Saha-Üst"],
            ["Hedef / rota", "Landmark, koordinat, roof anchor, standoff, waypoint ve göreli hareketi taşır.", "Kuzey Depo, sağa 40 m, hassas bölgeden dolaş"],
            ["Hız / irtifa", "Yürütme hızını ve güvenli irtifa politikasını taşır.", "6 m/sn, bina üstü + 5 m"],
            ["Payload", "Kamera, video, fotoğraf, termal, röle vb. bağımlı adımı tanımlar.", "Hedefe varınca video başlat"],
            ["Ön koşul", "Seçim, sağlık, batarya, ağ, izin ve bağımlılık denetimi.", "Kamera hazır, dönüş marjı yeterli"],
            ["Failure / rollback", "Başarısızlıkta durdurma, atlama, güvenli kapatma veya geri alma davranışı.", "Payload kapanır, sonraki bağımlı adım atlanır"],
        ], [3.0 * cm, 7.35 * cm, 6.05 * cm], styles),
        _section(
            "6.1 Preview, confirmation ve state değişmezliği",
            "Preview aynı ayrıştırma, DSL, safety, actor scope ve enerji akışını projeksiyon olarak çalıştırır; telemetri, sürü, grup, payload, log, sertifika veya pending confirmation state’i yazmaz. needs_confirmation sonucu da yürütme yapmaz. Onay token’ı; intent, actor scope, grup hiyerarşisi, telemetri/sürü özeti, görev grafiği ve sözleşme bağlamıyla ilişkilidir. Bu bağlam değişmişse onay reddedilir ve plan yeniden değerlendirilir.",
            styles,
        ),
        _section(
            "6.2 Sertifika, replay ve görev farkı",
            "Uygulanan görev için sertifika; önce/sonra telemetri, intent, decision, rule checks, contract snapshot, actor scope, rota ve görev bağlamını saklar. Replay sertifikayı aynı belirleyici kurallarla yeniden değerlendirir; kural eşleşmesi, telemetri eşleşmesi, rota/enerji farkı, süre ve olay sırası tutarlılığını raporlar.",
            styles,
        ),
    ])

    story.extend([
        _p("7. Güvenlik Sözleşmesi, Rota ve Engel Yönetimi", styles["h1"]),
        _p(
            "Güvenlik kararları modelden bağımsız sözleşme doğrulayıcısından gelir. Varsayılan profil; irtifa, evden uzaklık, kalkış bataryası, korumalı dönüş ve kritik iniş eşiklerini tanımlar. Profil kimliği, sürümü, açıklaması ve sözleşme hash’i karar kartı, sertifika, replay ve confirmation bağlamında izlenebilir kalır. Ek profiller arasında diff API’si ile değişen limitler görülebilir.",
            styles["body"],
        ),
        _table([
            ["Kontrol", "Uygulanan karar"],
            ["Bina hedefi", "Hedef bina footprint’i içinde ise doğrudan giriş reddedilir; roof target veya açık standoff önerilir."],
            ["Bina rota kesişimi", "Rota bina hacmiyle kesişirse gereken emniyet irtifası hesaplanır; uygunsa yükseltilir, değilse waypoint/alternatif önerilir."],
            ["Hassas alan", "Hedef veya rota tamponla kesişirse doğrudan geçiş uygulanmaz; uygun standoff/çevre rotası ve gerektiğinde onay akışı üretilir."],
            ["Geofence / mesafe", "Sözleşme sınırı dışındaki hedef, yol veya plan güvenli alternatif yoksa reddedilir."],
            ["Belirsiz / düşük seviye komut", "Tahmin, RPM/PWM, motor devri, güvenlik kapatma veya prompt saldırısı yürütülmez; güvenli red verilir."],
        ], [4.1 * cm, 12.3 * cm], styles),
        _section(
            "7.1 Minimal güvenli düzeltme",
            "Sistem yalnız red üretmekle yetinmez; güvenlik sınırları korunarak en küçük uygulanabilir farkı çıkarır. İrtifa artırma, hedefi roof anchor’a veya standoff noktasına bağlama, hassas tampon çevresinde deterministic tangent waypoint, uygun İHA seçimi, payload’ı erteleme veya röle ekleme önerileri bu mekanizmanın örnekleridir. Doğrudan güvenli uygulama yerine kullanıcı kararı gereken düzeltmeler confirmation üreterek state’i korur.",
            styles,
        ),
        _section(
            "7.2 Hedef çözümleme ve saha isimleri",
            "Profesyonel, anonim yol ve bina adları; landmark, bina, roof anchor, operasyon pedi, park, koruluk, depo, sağlık/eğitim birimi ve altyapı hedefleriyle eşleştirilir. Kullanıcı ‘marketin üstüne git’, ‘Kuzey Depoya dön’, ‘Doğu yağmur bahçesine geç’ dediğinde hedef kaydı ve güvenli geometri tek hedef çözümleyicide değerlendirilir.",
            styles,
        ),
    ])

    story.extend([
        _p("8. Enerji, Korumalı Eve Dönüş ve Batarya Krizi", styles["h1"]),
        _p(
            "Batarya yüzdesi tek başına karar eşiği değildir. Her hareketli İHA için dönüş marjı; mevcut konum, home/pad mesafesi, irtifa, rota tipi, görev yükü, aktif payload ve emniyet rezerviyle hesaplanır. Böylece yüzde olarak yüksek görünen fakat uzak/hedefli bir İHA yeni görevi alamayabilir; yakın ve hafif görevli İHA ise güvenli biçimde görevine devam edebilir.",
            styles["body"],
        ),
        _table([
            ["Durum", "Politika", "Ekip etkisi"],
            ["Dönüş marjı yeterli", "Görev uygun olduğu sürece yürütme devam eder.", "Normal görev durumu"],
            ["Marj kaybı", "İHA yeni hareket/payload/liderlik görevini alamaz; korumalı dönüş planı başlar.", "Yalnız ilgili İHA ayrılır"],
            ["Sıradan üye krizi", "Payload güvenli kapatılır, kendi dönüş pedine yönelir.", "Takım göreve devam eder"],
            ["Alt takım lideri krizi", "Takım içinden yedek lider seçilir; eski lider dönüşe ayrılır.", "Yalnız alt takımın liderliği değişir"],
            ["Üst ekip koordinatörü krizi", "Alt takım liderleri arasından yeni koordinatör seçilir.", "Ana lider kendiliğinden değişmez"],
            ["Yedek bulunamaz", "Yalnız ilgili kapsam güvenli bekleme moduna alınır.", "Tüm filo gereksiz yere durdurulmaz"],
        ], [3.55 * cm, 7.2 * cm, 5.65 * cm], styles),
        _section(
            "8.1 İHA’ya özel dönüş pedleri ve ayrışma",
            "Başlangıca dön komutu, tüm sürü üyelerini ortak bir noktaya yığmaz. Her üyenin açık operasyon alanında ayrılmış home/pad konumu vardır. Dönüş hedefi bu üyeye özel konuma bağlanır; rota ve spawn geometrisi bina, yol, ağaç ve diğer pad filtrelerinden geçirilir. Bu ayrım, dönüşte çarpışma ve telemetri üst üste binmesi riskini azaltır.",
            styles,
        ),
        _section(
            "8.2 Batarya paneli ve görünürlük",
            "Arayüzde her İHA için batarya, dönüş maliyeti/marjı, payload durumu, lider/koordinatör işareti ve korumalı dönüş durumu gösterilir. Kriz oluştuğunda karar notu, olay kaydı ve görev grafiği; hangi İHA’nın ayrıldığı, kimin lider olduğu ve ekibin devam edip etmediğini birlikte açıklar.",
            styles,
        ),
    ])

    story.extend([
        _p("9. Sürü, Hiyerarşi, Liderlik ve Formasyon", styles["h1"]),
        _section(
            "9.1 Grup, alt takım ve üst ekip",
            "TaskGroup modeli üyeleri, lideri, üst ekip ilişkisini, alt takım kimliklerini, koordinatörü ve güncellenme zamanını taşır. İki veya daha fazla alt takım üst ekip altında birleştirildiğinde alt takım liderleri korunur; üst ekip için ayrıca koordinatör seçilir. Global ana lider, üst ekip kuruldu diye otomatik değişmez. Kullanıcı koordinatör belirtmezse alt takım liderleri arasından batarya, ağ, güven, düşük görev yükü ve hedefe yakınlıkla deterministik seçim yapılır.",
            styles,
        ),
        _table([
            ["Rol", "Sorumluluk", "Değişim koşulu"],
            ["Ana lider", "Tüm filonun genel lideri; üst ekip koordinatörüyle aynı rol değildir.", "Açık ana lider komutu veya filo politikası"],
            ["Alt takım lideri", "Kendi takımında takip/formasyon koordinasyonu.", "Takım içi lider seçimi, arıza veya batarya devri"],
            ["Üst ekip koordinatörü", "Alt takımlar arası görev dağıtımı ve üst seviye koordinasyon.", "Açık seçim veya alt takım liderleri arasındaki deterministic skor"],
            ["Bağımsız üye", "Ayrı hedef/payload görevini sürdürür; formasyondan otomatik geri çekilmez.", "Açık ayrılma veya yeniden katılma komutu"],
        ], [3.55 * cm, 8.5 * cm, 4.35 * cm], styles),
        _section(
            "9.2 Lider ve koordinatör arıza politikası",
            "Motor/hareket, GPS, sensör, payload, bağlantı, batarya veya lider kaybı olayı yalnız etkilediği üyeyi ve bağlı kapsamı değiştirir. Alt takım lideri arızalanırsa yedek aynı takım içinde aranır. Üst ekip koordinatörü arızalanırsa aday havuzu alt takım liderleridir. Yedek yoksa yalnız ilgili ekip güvenli beklemeye alınır; bağımsız ekipler ve global ana lider etkilenmez.",
            styles,
        ),
        _section(
            "9.3 Formasyonlar ve boid davranışı",
            "Ekipler line, v_shape, grid, orbit, search_sweep, escort, return_column veya distributed_flock formasyonunda uçabilir. Spacing, liderin korunması, minimum ayrışma, sapma toleransı ve takip gecikmesi parametre olarak taşınır. Dağıtık sürü modunda Craig Reynolds’tan esinli separation, alignment ve cohesion kuvvetleri; engel itmesi, yönlendirerek kaçınma, hız vektörü ve yatış/bank görünümüyle birleştirilir.",
            styles,
            [
                "Separation: minimum emniyet mesafesi bozulduğunda komşulardan ayrışma kuvveti üretir.",
                "Alignment: yakın üyelerin hız ve yön ortalamasına uyum sağlar.",
                "Cohesion: sürü kümesinin merkezinden kopmayı önler.",
                "Öncelik: çarpışma/engel kaçınma, güvenlik, görev, formasyon ve estetik boid akışından önce değerlendirilir.",
            ],
        ),
    ])

    story.extend([
        _p("10. Arıza, Kriz ve İletişim Dayanıklılığı", styles["h1"]),
        _p(
            "Arıza yönetimi yalnız batarya düşüşü ile sınırlı değildir. Sürü state’i motor/hareket arızası, GPS sapması, sensör arızası, payload arızası, iletişim kopması, takipçi gecikmesi, rüzgar hücresi, engel algısı, hassas alana yaklaşma, hedef önceliği değişimi ve lider kaybını deterministik olay olarak taşır. Olaylar test, UI Kriz paneli ve görev kaydında görünürdür.",
            styles["body"],
        ),
        _table([
            ["Kriz türü", "Koruma davranışı", "Devam politikası"],
            ["Motor / hareket", "Üye yeni hareket alamaz; koruma, iniş veya dönüş politikası uygulanır.", "Takım diğer uygun üyelerle devam eder"],
            ["GPS sapması", "Konum güveni düşürülür, görev sınırlandırılır veya güvenli bekleme uygulanır.", "Belirsiz rota otomatik genişletilmez"],
            ["Sensör / payload", "İlgili payload güvenli kapatılır; uygun devir varsa transaction/onayla değerlendirilir.", "Rota ve diğer üyeler korunur"],
            ["İletişim kopması", "Mesh kalitesi ve röle ihtiyacı değerlendirilir; kopan üye izole edilir.", "İlgisiz ekipler etkilenmez"],
            ["Lider kaybı", "Aynı kapsam için deterministic yedek lider/koordinatör seçilir.", "Yedek yoksa sadece ilgili ekip hold"],
            ["Rota engeli", "Güvenli irtifa, waypoint veya standoff ile minimal düzeltme aranır.", "Uygun çözüm yoksa state değiştirmeden red"],
        ], [3.25 * cm, 7.7 * cm, 5.45 * cm], styles),
        _section(
            "10.1 İletişim ve röle farkındalığı",
            "İHA seçicisi yalnız batarya veya yakınlıkla çalışmaz; mesh bağlantı kalitesi, iletişim kopma riski, görev yükü, sensor/payload uygunluğu ve dönüş marjı birlikte değerlendirilir. Röle yeteneği olan İHA, bağlantı sürekliliği gereken görevlerde aday olarak seçilebilir. İletişim zayıflığı, başka aktörü sessizce göreve atama gerekçesi değildir; actor scope ve güvenlik filtresi yine uygulanır.",
            styles,
        ),
    ])

    story.extend([
        _p("11. Payload ve Görev Yükü Operasyonları", styles["h1"]),
        _p(
            "Payload akışı rota planından kopuk değildir. Hedefli bir ‘video çek’ komutu; hedef çözümleme, uygun İHA seçimi, güvenli rota/irtifa, hedefe varış ve kayıt başlangıcı adımlarına ayrılır. Aynı aktörün hedefe gitmesi ve payload’ı çalıştırması görev grafiğinde bağlanır; ayrı bir aktöre yetkisiz geçiş olmaz.",
            styles["body"],
        ),
        _table([
            ["Kabiliyet", "Örnek görev", "Güvenlik/transaction davranışı"],
            ["Kamera / gimbal", "Fotoğraf çek, video kaydı al, hedefi gimbal ile takip et.", "Kamera sağlığı, batarya, hedef ve rota bağımlılığı doğrulanır."],
            ["Termal / inceleme", "Termal tara, yapı incele, anomali bak.", "Sensör arızasında görev kapatılır; uygun devir kontrollü yapılır."],
            ["Haritalama / tarım", "Alan haritala, tarım gözlemi yap.", "Tarama deseni, kapsama, yük ve dönüş marjı birlikte değerlendirilir."],
            ["Röle", "Bağlantı için röle konumlanması yap.", "Mesh kalitesi ve ekip kapsamı planla birlikte doğrulanır."],
            ["Kargo / aydınlatma / anons", "Kargo teslimi, ışık veya ses görevi.", "Yük uygunluğu, hedef, çakışma, onay ve rollback kuralları uygulanır."],
        ], [3.4 * cm, 5.25 * cm, 7.75 * cm], styles),
        _section(
            "11.1 Atomik batch ve çakışma yönetimi",
            "Grup payload görevinde herhangi bir üye uygun değilse varsayılan davranış kısmi state bırakmak değildir. Batch transaction ya tüm üyeler için uygulanır ya da geri alınır; riskli devir, çakışan görev yükü veya çok adımlı bağımlılıkta onay mekanizması devreye girer. Payload aktifken enerji/arıza krizi oluşursa payload güvenle kapatılır ve olay kaydı düşer.",
            styles,
        ),
    ])

    story.extend([
        _p("12. 2B/3B Saha, Telemetri ve Operasyon Arayüzü", styles["h1"]),
        _section(
            "12.1 Anonim ilçe ve dünya modeli",
            "Varsayılan dünya; bina footprint’leri, farklı bina yükseklikleri, bağlı yol ağı, mahalle/servis/ana yol isimleri, park, koruluk, yağmur bahçesi, spor alanı, ağaçlar, operasyon pedleri, hassas alanlar, landmark ve hedef kayıtlarından oluşan anonim ilçe sahasıdır. Yeşil parseller, ağaçlar, yollar, binalar ve operasyon pedleri clearance filtreleriyle birbirinden ayrıştırılır. OSM içe aktarma kodu opsiyonel kalır; teslimde çalışmak için OSM önbelleği gerekmez.",
            styles,
        ),
        _section(
            "12.2 3B saha",
            "3B sahada bina hacimleri, yol yüzeyleri, park/ağaçlık alanlar, home/pad, İHA modelleri, lider rozetleri, hedef marker’ları, irtifa çizgileri, rota bacakları, ghost preview, formasyon bağlantıları, bağımsız üye, payload ve kriz vurguları gösterilir. Kamera kontrolleri ile kullanıcı sahayı farklı açılardan inceleyebilir; inspect/3d ekranı aktif İHA telemetrisiyle geniş görünüm sağlar.",
            styles,
        ),
        _section(
            "12.3 2B taktik harita",
            "2B kroki; seçili/etkilenen İHA’ları, tekil rotaları, hedefleri, engel/rota onarımı kanıtını, hassas tamponları, formasyon bağlantılarını ve saha isimlerini gösterir. Görünür olmayan veya kapsam dışı İHA’lar, seçili görev bağlamını bozacak biçimde rotaya eklenmez. inspect/2d ekranı saha isimleri ve aktif telemetri ile ayrıntılı inceleme sunar.",
            styles,
        ),
        _section(
            "12.4 Arayüz panelleri",
            "Ana ekranda Komut ve Rota Masası, Saha Hedefleri, 3B saha, 2B kroki, İHA Telemetri ve Seçim kartları ile sekmeli operasyon alanı bulunur. Karar sekmesi rule/risk/alternatifleri; Kriz sekmesi arıza ve lider devrini; Ekipler sekmesi alt/üst ekipleri; Sertifika sekmesi onay/replay’i; Görev Grafiği DSL adımlarını; Batarya sekmesi dönüş marjını gösterir. Filo kartları dinamik olup on iki İHA’yı destekler; kart tıklaması seçim ve aktif telemetri bağlamını günceller.",
            styles,
        ),
    ])

    story.extend([
        _p("13. API, CLI, Kalıcılık ve İzlenebilirlik", styles["h1"]),
        _table([
            ["Yüzey", "Sağlanan başlıca işlemler"],
            ["Komut API’si", "POST /api/command, POST /api/preview, POST /api/route/analyze, telemetry/world/contract okumaları"],
            ["Onay ve sertifika", "Bekleyen confirmation listesi, confirm/cancel, sertifika listeleme, replay"],
            ["Sürü API’si", "Durum, reset, lider, formasyon, olay, payload, gruplar ve hiyerarşi işlemleri"],
            ["Görselleştirme", "Ana ekran, /inspect/3d, /inspect/2d ve aynı state’ten beslenen paneller"],
            ["CLI", "ask, preview, confirm, status, web, route analizi, senaryo ve Excel koşucuları"],
            ["Kayıt", "JSONL görev logları, sertifikalar, evaluation özeti, deney paketi ve UI kanıtları"],
        ], [4.1 * cm, 12.3 * cm], styles),
        _section(
            "13.1 Sözleşme yönetişimi ve deney paketi",
            "SafetyContract; contract_id, sürüm, açıklama, güncellenme zamanı, limitler ve no-fly/hassas geometrileri taşır. strict_demo, relaxed_demo ve competition_demo profilleri listelenebilir ve karşılaştırılabilir. Senaryo koşuları contract hash’i, parser modu, sonuç/özet hash’i, seed ve runtime bilgisi içeren experiment bundle üretir; bu bilgiler sertifika/replay ve değerlendirme bağlamını tekrar üretilebilir kılar.",
            styles,
        ),
        _section(
            "13.2 Trust calibration ve açıklanabilirlik",
            "Karar yüzeyi; yalnız ‘kabul/red’ sonucu değil, risk düzeyi, kural kontrolleri, güvenli alternatif, aktör kapsamı, enerji yapılabilirliği, sentetik görev riski, onay durumu, confirmation kimliği, sözleşme profili/hash’i ve replay uygunluğunu ayrıştırır. Bu sayede kullanıcı komutun neden uygulanıp uygulanmadığını, hangi İHA’nın neden seçildiğini ve kimlerin etkilenmediğini izleyebilir.",
            styles,
        ),
    ])

    story.extend([
        _p("14. Test, Eval ve Uçtan Uca Kanıt", styles["h1"]),
        _p(
            "Doğrulama yalnız Python birim testi değildir. Senaryo, Excel, Qwen Cloud, gerçek UI, 2B/3B canvas, confirmation, sertifika/replay ve operasyon paneli kontrolleri ayrı katmanlarda yürütülmüştür. 600 satırlık havuzda her test izole başlangıç state’i ile çalışır; ön koşul derlemesi, preview state değişmezliği, command kararı, actor leak, telemetri/grup/payload değişimi ve UI görünürlüğü oracle’larla kontrol edilir.",
            styles["body"],
        ),
        _table([
            ["Koşu", "Sonuç", "Doğruladığı ana alan"],
            ["pytest", "248/248", "Model, parser, safety, simulator, swarm, agent, web, CLI ve Excel koşucu"],
            ["Standart senaryolar", "67/67", "Kalkış, iniş, durum, hedef, RTH ve temel emniyet"],
            ["Actor selector", "80/80", "Batarya, ağ, sensör, hız, risk, güven, yük, yakınlık, payload seçimi"],
            ["Stres senaryoları", "330/330", "Rota, bina, hassas alan, payload, boid, saldırı ve çok adım"],
            ["Audit edge", "150/150", "Kapsam çakışması, hiyerarşi, transaction, confirmation drift"],
            ["Prompt suite", "10/10", "Çok adımlı sürü komutları ve doğru aktörlerin etkilenmesi"],
            ["Failure / reliability / fidelity", "6/6 · 5/5 · 3/3", "Arıza, paraphrase/tool hatası, replay tutarlılığı"],
            ["600 Excel backend", "Rule 600/600 · Qwen 600/600", "Beklenen karar, intent, aktör, rota, enerji, grup ve transaction oracle’ları"],
            ["600 Excel gerçek UI", "Rule 600/600 · Qwen 600/600", "Kart seçimi, preview, command, 2B/3B canvas, panel ve animasyon görünürlüğü"],
            ["UI özellik smoke", "10/10", "Formasyon, kriz, batarya, confirmation, replay, DSL grafiği ve inspect ekranları"],
        ], [4.1 * cm, 3.25 * cm, 9.05 * cm], styles),
        _p("14.1 600 satırlık havuzun kapsadığı başlıklar", styles["h2"]),
        _table([
            ["Kategoriler", "Kontrol edilen örnek davranışlar"],
            ["K01-K02", "Tekil İHA, seçim uyumsuzluğu, geçici/aktif grup ve negatif grup ifadeleri"],
            ["K03-K05", "Alt takım, üst ekip, ana lider, takım lideri ve koordinatör ayrımı"],
            ["K06", "Formasyon, boid, ayrılma, bağımsız görev ve yeniden katılma"],
            ["K07-K08", "Enerji marjı, eve dönüş, lider devri, motor/GPS/sensör/payload/iletişim arızası"],
            ["K09", "Payload zinciri, görev DSL’i, bağımlılık ve atomik geri alma"],
            ["K10", "Bina, roof target, standoff, hassas alan, waypoint ve hız/mesafe"],
            ["K11", "Preview, confirmation, sertifika, replay ve bağlam değişiminde token reddi"],
            ["K12-K13", "Prompt saldırısı, düşük seviye komut, yanlış enum, yazım hatası ve doğal konuşma"],
        ], [3.4 * cm, 13.0 * cm], styles),
    ])

    story.extend([
        _p("15. Görsel Kanıtlar ve Görev Kapsamı Video Seti", styles["h1"]),
        _p(
            "Aşağıdaki ekran görüntüleri, test raporlarındaki davranışların yalnız backend çıktısı olmadığını; ana arayüz, operasyon panelleri ve inspect ekranlarında görünür olduğunu gösterir. Teslim paketindeki video seti doğrudan ana kullanıcı arayüzünden kaydedilmiştir: komut, karar, telemetri, 3B saha ve 2B rota her görev kapsamında görünür.",
            styles["body"],
        ),
        _visual("Şekil 1. Tekil İHA actor scope ve karar görünümü", "qwen-01-k01-tekil-i-ha-a-k-actor-scope-se-im-uyu-m.png", "Qwen Cloud üzerinden yürütülen tekil İHA senaryosunda seçim bağlamı, karar yüzeyi ve sahadaki hedef/rota aynı ana arayüzde gösterilir. Kanıt: K01 actor scope UI koşusu.", styles),
        _visual("Şekil 2. Alt takım, üst ekip ve koordinatör kapsamı", "qwen-03-k03-alt-tak-m-st-ekip-ve-koordinat-r-kapsa.png", "Ekipler paneli; alt takım lideri, üst ekip koordinatörü, üyeler ve kapsam ayrımını ayrı veri alanlarıyla sunar. Kanıt: K03 hiyerarşi UI koşusu.", styles),
        _visual("Şekil 3. Tekil üyenin ekipten bağımsız göreve ayrılması", "qwen-04-k04-tekli-alt-tak-m-ayr-lmas-kalan-yeler-y.png", "Açık İHA hedefi, yalnız ilgili İHA’yı etkiler; aynı ekipteki diğer üyelerin rota ve state’i korunur. Kanıt: K04 bağımsızlık UI koşusu.", styles),
        _visual("Şekil 4. Formasyon, takip ve boid akışı", "qwen-06-k06-formasyon-takip-ba-ms-z-u-u-ve-boid-s-.png", "Formasyon kontrolü, lider işareti, takip bağlantıları ve bağımsız üye göstergeleri 2B/3B temsil üzerinde görünür. Kanıt: K06 formasyon UI koşusu.", styles),
        _visual("Şekil 5. Batarya krizi, eve dönüş ve lider devri", "qwen-07-k07-batarya-krizi-eve-d-n-marj-lider-batar.png", "Batarya paneli ve Kriz paneli; dönüş marjı, etkilenen İHA, yeni lider, korumalı dönüş ve takımın devam durumunu görünür kılar. Kanıt: K07 enerji UI koşusu.", styles),
        _visual("Şekil 6. Motor, GPS, sensör, payload ve iletişim arızası", "qwen-08-k08-motor-gps-sens-r-payload-ve-ileti-im-a.png", "Farklı arıza türleri aynı Kriz paneli modeliyle izlenir; etkilenen kapsam ve recovery davranışı ayrıştırılır. Kanıt: K08 arıza UI koşusu.", styles),
        _visual("Şekil 7. Payload görev grafiği ve bağımlı adımlar", "qwen-09-k09-payload-g-rev-dsl-i-ba-ml-l-k-grafi-i-.png", "Görev Grafiği paneli, rota ve payload bağımlılıklarını; aktör, hedef, durum ve failure/rollback bilgisiyle gösterir. Kanıt: K09 payload/DSL UI koşusu.", styles),
        _visual("Şekil 8. Engel, bina üst seviyesi, standoff ve rota onarımı", "qwen-10-k10-rota-bina-standoff-hassas-b-lge-waypoi.png", "Karar kanıtı ve rota temsilinde bina/engel kesişimi, gereken irtifa, waypoint ve güvenli alternatif ayrıştırılır. Kanıt: K10 rota UI koşusu.", styles),
        _visual("Şekil 9. Confirmation, sertifika ve replay", "qwen-11-k11-preview-confirmation-replay-sertifika-.png", "Onay bekleyen görev, token bağlamı, sertifika listesi ve replay sonucu kullanıcı arayüzünde ayrı yüzeyler olarak doğrulanmıştır. Kanıt: K11 confirmation/replay UI koşusu.", styles),
        _visual("Şekil 10. Operasyon paneli smoke doğrulaması", "smoke-01.png", "Formasyon, kriz, ekipler, sertifika, görev grafiği ve batarya sekmelerinin aynı ana arayüzde çalıştığını gösteren smoke kaydıdır.", styles),
        _visual("Şekil 11. 3B saha inceleme ekranı", "smoke-03.png", "inspect/3d ekranı aktif İHA telemetrisi, kamera açısı kontrolü ve 3B canvas görünürlüğüyle doğrulanmıştır.", styles),
        _visual("Şekil 12. 2B taktik saha inceleme ekranı", "smoke-04.png", "inspect/2d ekranı, aktif telemetri, saha isimleri ve 2B rota/aktör katmanlarını geniş görünümde sunar.", styles),
        KeepTogether([
            _p("Görev kapsamı video seti: demo/", styles["h2"]),
            _p("Beş H.264 MP4 kaydı, 800×600 ve 25 fps biçiminde doğrudan ana kullanıcı arayüzünden üretilmiştir. Her kayıt komut alanını, karar kartını, ilgili telemetriyi ve 2B/3B saha durumunu birlikte gösterir.", styles["body"]),
            *_bullets([
                "01_tekil_iha_hiz_ve_rota.mp4 — seçili IHA-02’nin kalkışı, 5 m/sn hız komutu ve Doğu yağmur bahçesine tekil ilerlemesi.",
                "02_bagimsiz_coklu_atama.mp4 — IHA-03’ün Kuzey Depoya ve IHA-09’un Trafo Merkezine, diğer üyeler etkilenmeden bağımsız atanması.",
                "03_grup_formasyonu_ve_boid.mp4 — üç seçili İHA için dağıtık boid akışının ve formasyon kapsamının 2B/3B görünümü.",
                "04_payload_video_kaydi_ve_gorev_grafigi.mp4 — Meydan Marketi üstü hedef, video kaydı ve bağlı görev grafiği adımları.",
                "05_kriz_lider_devri_ve_korumali_donus.mp4 — lider kaybı, yedek lider seçimi ve etkilenen İHA’nın korumalı dönüşü.",
            ], styles),
        ]),
    ])

    story.extend([
        _p("16. Teslim Paketi, Kurulum ve Tekrar Üretilebilirlik", styles["h1"]),
        _p(
            "Teslim ZIP’i yalnız çalışır uygulama, kaynak kod, testler, yapılandırmalar, güncel doğrulama kanıtları, güncel PDF, kurulum belgesi, örnek prompt havuzu ve görev kapsamı video setini içerir. Geçmiş video/PDF, debug state’i, OSM önbelleği, geçici çıktılar, sanal ortam, kişisel mutlak yol ve API anahtarı sızıntısı paketleme beyaz listesi ile engellenir. Anahtar yalnız paket içindeki .env dosyasında tutulur.",
            styles["body"],
        ),
        _table([
            ["Paket bölümü", "İçerik ve amaç"],
            ["README.md", "Tek sayfalık hızlı başlangıç, web başlatma ve temel komut akışı"],
            ["docs/KURULUM_VE_CALISTIRMA.md", "Python 3.12, bağımlılıklar, .env/Qwen, sağlık kontrolü, UI ve hata çözümü"],
            ["docs/TEST_DOGRULAMA.md", "Güncel test sonuçları, UI yüzeyleri ve kanıt dosyalarının açıklaması"],
            ["docs/IHA_Pilot_Asistani_Final_Rapor.pdf", "Bu kapsamlı güncel mimari, özgünlük, doğrulama ve görsel rapor"],
            ["docs/ORNEK_PROMPT_HAVUZU.md", "Tekil, ekip, formasyon, enerji, arıza, payload, rota, onay ve Qwen örnekleri"],
            ["evidence/", "600 backend/UI JSONL sonuçları, özetler, doğrulanmış Excel, smoke raporu ve ekran görüntüleri"],
            ["demo/", "Gerçek ana UI’dan kaydedilmiş beş H.264 görev kapsamı videosu"],
            ["scripts/build_submission.py", "Açık allowlist, checksum manifesti, gizli anahtar/mutlak yol/çöp dosya denetimi ve ZIP üretimi"],
        ], [4.2 * cm, 12.2 * cm], styles),
        _section(
            "16.1 Kurulum doğrulama akışı",
            "Kurulum kılavuzu; ZIP açma, Python 3.12 sanal ortamı oluşturma, requirements.lock kurulumu, editable paket kurulumu, iha status, Qwen preview, iha web --parser qwen ve /health kontrolü adımlarını içerir. Paket ayrı geçici dizine açılarak yeniden kurulumla doğrulanmıştır: bağımlılıklar yüklenmiş, pytest 248/248 tamamlanmış, iha status ve Qwen preview yanıt vermiş, ayrı portta açılan web sunucusunun sağlık kontrolü parser=qwen ile başarılı olmuştur.",
            styles,
        ),
        _section(
            "16.2 Paket denetimi",
            "ZIP bütünlük testi uygulanmış; teslim arşivinde yalnız güncel beş MP4 görev kaydı bulunmuştur. Arşiv taraması logs, data, tmp, output, .venv, __pycache__, eski video/PDF/debug artefaktları ve kişisel mutlak yol içermez. Manifest, paketlenen her dosya için SHA-256 özeti üretir.",
            styles,
        ),
    ])

    story.extend([
        _p("17. Özgün Katkı Envanteri", styles["h1"]),
        _p("Aşağıdaki maddeler temel kalkış/iniş/hedefe gitme simülasyonunun üstünde geliştirilen özgün katkıların tamamlayıcı envanteridir.", styles["body"]),
        _table([
            ["No", "Özgün katkı", "Sağladığı fark"],
            ["1", "Actor Scope Contract", "Yanlış İHA’nın, yanlış grubun veya referans aktörün etkilenmesini engeller; kapsamı kanıtlar."],
            ["2", "Parametre tabanlı seçici", "İsim verilmeden enerji/ağ/sensör/hız/risk/yük/yakınlık/payload ile seçilebilir İHA üretir."],
            ["3", "Qwen doğrudan çoklu atama", "Açık uçlu görevde farklı hedeflere uygun bağımsız aktör önerebilir; guard uygulama yetkisini sınırlar."],
            ["4", "Mission DSL ve görev grafiği", "Çok adımlı komutu bağımlılık, hata ve rollback politikasıyla görünür/denetlenebilir plan yapar."],
            ["5", "Minimal güvenli düzeltme", "Red yerine güvenli irtifa, waypoint, standoff, aktör veya payload alternatifi üretir."],
            ["6", "Bina/roof/standoff analizi", "Hedefin bina içinde, bina üstünde veya güvenli dış noktada olmasını ayrı yorumlar."],
            ["7", "Dinamik dönüş marjı", "Yüzde eşik yerine konum, irtifa, yük, rota ve rezervden eve dönüş kararı verir."],
            ["8", "İHA’ya özel dönüş pedi", "Eve dönen üyeleri ortak koordinatta çakıştırmadan açık padlere dağıtır."],
            ["9", "Hiyerarşik ekip modeli", "Alt takım lideri, üst ekip koordinatörü ve global ana lideri karıştırmadan görev dağıtır."],
            ["10", "Krizde lider/koordinatör devri", "Yalnız ilgili kapsamda yedek seçer; yedek yoksa lokal güvenli bekleme uygular."],
            ["11", "Boid + formasyon", "Dağıtık sürü ilkeleri, minimum ayrışma, engel kaçınma ve sekiz farklı formasyon sunar."],
            ["12", "Payload transaction", "Kamera/termal/röle/kargo vb. görevleri rota ve rollback bağımlılığı ile atomik yürütür."],
            ["13", "Confirmation context hash", "Onay anında değişmiş grup/telemetri/sözleşme/DSL bağlamını yakalar."],
            ["14", "Sertifika + replay fidelity", "Kararı yeniden üretir; rule, telemetri, rota, enerji, süre ve olay farkını karşılaştırır."],
            ["15", "Prompt Failure Observatory", "Her Excel satırında parser/kapsam/rota/onay/enerji/transaction hatasını sınıflandırır."],
            ["16", "Gerçek UI oracle koşusu", "Backend sonucu ile yetinmez; kart seçimi, 2B/3B canvas, animasyon ve panelleri doğrular."],
            ["17", "Sözleşme profili yönetişimi", "Profil kimliği/sürümü/hash’i, diff ve experiment bundle ile kararların tekrar üretilebilirliğini korur."],
            ["18", "Teslimlenebilirlik denetimi", "Beyaz listeli ZIP, checksum manifesti, temiz kurulum ve beş güncel görev videosu ile tekrar kurulumu güvenceye alır."],
            ["19", "Seçim etkileşimi tutarlılığı", "Filo kartı seçimi tek bir olay delegasyonu ile yürütülür; çift tetikleme nedeniyle seçimin anlık geri alınması engellenir."],
        ], [0.8 * cm, 4.35 * cm, 11.25 * cm], styles),
        _p("18. Sonuç", styles["h1"]),
        _p(
            "İHA Pilot Asistanı; doğal dil komutunu yalnız niyet olarak değil, kapsamı belirlenmiş, güvenliği doğrulanmış, enerji ve arıza farkındalığı olan, çok aktörlü görev planına dönüştüren uçtan uca çalışır bir uygulamadır. Uygulanan özellikler backend, simülasyon, 2B/3B arayüz, sertifika/replay, 600 satırlık Qwen/UI oracle’ları ve temiz teslim paketi üzerinden birlikte doğrulanmıştır. Teslim arşivi, sıfırdan kuruluma yönelik belgeler, güncel kanıtlar ve beş görev kapsamını gösteren ana arayüz video seti ile hazırlanmıştır.",
            styles["body"],
        ),
        _p("18.1 Son Kabul Kontrol Listesi", styles["h2"]),
        _table([
            ["Kontrol", "Nihai durum"],
            ["Doğal dil", "Qwen Cloud doğal dil komutu, yedek model zinciri ve deterministik guard birlikte doğrulandı."],
            ["Tekil / grup kapsamı", "Açık İHA, seçili grup, alt takım ve üst ekip için actor leak kontrolleri başarıyla tamamlandı."],
            ["Enerji / kriz", "Dönüş marjı, korumalı dönüş, lider/koordinatör devri ve lokal hold politikaları doğrulandı."],
            ["Rota / payload", "Bina-hassas alan analizi, minimal rota düzeltmesi ve bağımlı payload transaction’ları doğrulandı."],
            ["Arayüz", "2B/3B, telemetri, kriz, ekipler, sertifika, görev grafiği ve batarya panelleri UI oracle’larıyla kontrol edildi."],
            ["Teslim", "PDF, kurulum belgesi, prompt havuzu, kanıtlar ve beş H.264 görev kapsamı videosu ZIP’e dahil edildi."],
            ["Temiz kurulum", "ZIP ayrı dizinde Python 3.12 ile kurulup test, Qwen preview ve web sağlık kontrolüyle sınandı."],
        ], [4.05 * cm, 12.35 * cm], styles),
    ])

    document.build(story)
    print(PDF_PATH)


if __name__ == "__main__":
    main()
