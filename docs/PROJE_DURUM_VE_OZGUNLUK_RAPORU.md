# İHA Pilot Asistanı Proje Durumu ve Özgün Katkılar Raporu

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

Proje; kaynak kod, testler, yapılandırma, Qwen ayarları, güncel PDF, sıfırdan
kurulum kılavuzu, doğrulama belgeleri ve 600 satırlık kanıtlarla birlikte
sunulur.
