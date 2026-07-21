# Final Test ve Doğrulama Özeti

Bu belge 20.07.2026 tarihindeki güncel final koşusunun sonuçlarını içerir. Makinece okunabilir ayrıntılar `evidence/` klasöründedir.

## Sonuç Özeti

| Doğrulama | Sonuç |
|---|---:|
| Python test paketi | 248/248 geçti |
| Standart senaryolar | 67/67 geçti |
| Parametre tabanlı aktör seçici | 80/80 geçti |
| Stres senaryoları | 330/330 geçti |
| Audit edge senaryoları | 150/150 geçti |
| Çok adımlı prompt paketi | 10/10 geçti |
| Arıza senaryoları | 6/6 geçti |
| Reliability lab | 5/5 geçti |
| Replay fidelity kontrolü | 3/3 geçti |
| 600 Excel, rule parser | 600/600 geçti |
| 600 Excel, Qwen Cloud | 600/600 geçti |
| 600 Excel, gerçek UI + rule | 600/600 geçti |
| 600 Excel, gerçek UI + Qwen Cloud | 600/600 geçti |
| Operasyon paneli UI smoke | 10/10 kontrol geçti |
| Görsel görev akışı örnekleri | Başlangıç, hareket ve son durum arayüz üzerinden doğrulandı |
| Temiz teslim kurulumu | ZIP bütünlüğü, Python 3.12 kurulumu, 248/248 pytest, Qwen preview ve web sağlık kontrolü geçti |

## UI Üzerinden Kanıtlanan Yüzeyler

- On iki İHA kartının dinamik görünürlüğü ve tekil seçim.
- Geçici seçim/ekip bağlamında formasyon değişimi ile 2B/3B canvas güncellemesi.
- Motor arızası sonrasında etkilenen İHA, lider devri, takım sürekliliği ve eve dönüş bilgisinin Kriz panelinde görünmesi.
- İHA bazlı batarya, dönüş maliyeti, görev payı ve durum satırlarının Batarya panelinde görünmesi.
- Onay bekleyen görevin arayüzden onaylanması.
- Kabul edilmiş görev sertifikasının arayüzden replay edilmesi ve `Replay eşleşti` sonucunun görünmesi.
- Görev DSL adımlarının Görev Grafiği panelinde görünmesi.
- `/inspect/3d` kamera açıları, aktif İHA telemetrisi ve 3B canvas.
- `/inspect/2d` aktif İHA telemetrisi, saha isimleri ve 2B canvas.

## Davranış Kapsamı

- Açık İHA adı yalnız belirtilen İHA’yı etkiler; seçim uyuşmazlığında görev reddedilir.
- Aktif grup, alt takım ve üst ekip bağlamı ayrı uygulanır; lider ve koordinatör rolleri birbirine karışmaz.
- Batarya, dönüş maliyeti, irtifa, payload ve hedef mesafesi birlikte değerlendirilir. Kritik İHA yeni hareket, payload veya liderlik görevi alamaz.
- Lider/koordinatör arızasında ilgili kapsamda yedek seçilir; yedek yoksa yalnız o kapsam güvenli beklemeye alınır.
- Preview state değiştirmez. Reddedilen veya onay bekleyen görevler telemetri, sürü, grup ve payload state’ini değiştirmez.
- Qwen Cloud sonucu, görev DSL’i ve deterministik guard üzerinden güvenlik, aktör kapsamı, rota ve enerji kurallarına bağlanır.
- Qwen Cloud, açık uçlu görevlerde salt-okunur filo envanterinden geçerli tekil veya çoklu bağımsız aktör ataması önerebilir; geçerli atama yalnız seçilen/uygun İHA’ları etkiler. Son ek regresyonda iki ayrı hedef için IHA-03 ve IHA-09 tekil olarak yürütülmüş, diğer İHA’lar ve ana lider sabit kalmıştır.
- Hedefli payload görevi sonrasında “başlangıca dön” denildiğinde İHA kendi operasyon pedine döner; ortak dönüş noktası nedeniyle ayrışma ihlali oluşturmaz. Koşullu rota ifadesindeki engel adı, ilk açık hedefin yerine geçirilmez.

## Kanıt Dosyaları

- `excel_600_rule_results.jsonl` ve `excel_600_qwen_results.jsonl`: backend Excel koşuları.
- `ui_600_rule_results.jsonl` ve `ui_600_qwen_results.jsonl`: gerçek arayüz üzerinden koşulan Excel kanıtları.
- `ui_smoke_report.json`: operasyon panelleri ve inspect ekranları.
- `IHA_Pilot_Asistani_Test_Prompt_Havuzu_600_dogrulanmis.xlsx`: kaynak Excel’in sonuç sütunları eklenmiş kopyası.
- `ui_samples/`: kategori ve operasyon paneli ekran görüntüleri.
- `final_validation.json`, `scenario_summary.json`, `pytest_summary.txt`: final özetleri.

`pytest` koşusunda bağımlılık geçişine ilişkin bir Starlette deprecation uyarısı görüldü; test başarısızlığı veya uygulama hatası yoktur.

## Kurulum Doğrulama Notu

Uygulama ayrı bir geçici dizinde Python 3.12 sanal ortamıyla yeniden kurulmuş;
`requirements.lock`, editable paket kurulumu, `pytest -q`, `iha status`, Qwen
Cloud ile state değiştirmeyen preview ve ayrı porttaki `/health` çağrısı
başarıyla doğrulanmıştır.
