# Kurulum ve Çalıştırma Kılavuzu

## Gereksinimler

- Python 3.12
- Qwen Cloud API erişimi
- İnternet bağlantısı
- Güncel bir masaüstü tarayıcı (Chrome, Edge, Firefox veya Safari)

Bu GitHub deposu API anahtarı içermez. Klonlama sonrasında `.env.example`
dosyasını `.env` olarak kopyalayıp Qwen Cloud anahtarınızı ekleyin. Uygulama
paket kök dizininden çalıştırıldığında bu dosyayı otomatik yükler. macOS,
Ubuntu/Linux ve Windows üzerinde işletim sistemine özgü bir servis, yerel model
veya derleme adımı gerekmez.

## Sıfırdan Kurulum

macOS ve Linux:

```bash
git clone https://github.com/tunayalc/iha-asistan.git
cd iha-asistan
cp .env.example .env
PYTHON_BIN=python3.12
$PYTHON_BIN --version
$PYTHON_BIN -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.lock
python -m pip install -e .
```

Windows PowerShell:

```powershell
git clone https://github.com/tunayalc/iha-asistan.git
cd iha-asistan
Copy-Item .env.example .env
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.lock
python -m pip install -e .
```

Kurulum tamamlandığında aşağıdaki iki komut çalışmalıdır:

```bash
iha --help
iha status
```

## Qwen Cloud Yapılandırması

`.env` içindeki temel alanlar:

```dotenv
IHA_PARSER_MODE=qwen
QWEN_API_KEY=...
IHA_QWEN_BASE_URL=https://dashscope-intl.aliyuncs.com/compatible-mode/v1
IHA_QWEN_MODEL=qwen3.7-plus
IHA_QWEN_FALLBACK_MODELS=qwen3.7-max,qwen3.6-plus,qwen3.6-flash,qwen3.5-plus,qwen3.5-flash,qwen-plus,qwen-flash
```

`DASHSCOPE_API_KEY` de desteklenir. Birincil model kullanılamazsa yedek zincir sırayla denenir. Model doğal dildeki görev niyetine göre envanterdeki geçerli İHA’lara tekil veya çoklu atama önerebilir. Öneri; açık İHA adı, kullanıcı seçimi, grup bağlamı, sağlık, batarya, rota ve güvenlik kurallarıyla uygulama içindeki deterministik katmanda doğrulanır. Geçerli atama bulunmazsa model bir İHA uyduramaz veya kapsamı genişletemez.

Bağlantıyı state değiştirmeyen bir komutla sınayın:

```bash
iha preview --parser qwen "Mevcut durumu göster"
```

## Web Arayüzü

```bash
iha web --parser qwen
```

Ardından [http://127.0.0.1:8000](http://127.0.0.1:8000) adresini açın. Port doluysa:

```bash
iha web --parser qwen --port 8010
```

Sağlık kontrolü:

```bash
curl http://127.0.0.1:8000/health
```

Beklenen yanıt `ok: true` ve `parser: qwen` alanlarını içerir.

## Kullanım Akışı

1. **İHA Telemetri ve Seçim** kartlarından tek İHA, geçici seçim veya kayıtlı ekip bağlamını belirleyin.
2. Komut alanına görevi yazın. Açıkça adı geçen İHA yalnız kendisini etkiler; seçili değilse görev reddedilir.
3. **Önizle** ile rota, aktör kapsamı, enerji ve risk projeksiyonunu state değiştirmeden görüntüleyin.
4. **Görevi analiz et** ile komutu yürütün.
5. Onay gerektiren görevlerde karar kartı veya **Sertifika** panelinden **Onayla** seçeneğini kullanın.
6. 2B/3B sahada rota, hedef, formasyon ve aktör durumunu; sağ panelde karar, kriz, ekip, görev grafiği ve batarya bilgisini izleyin.

Örnek komutlar:

```text
İHA-03 sağa 20 metre git.
Şarjı en yüksek İHA batı koruluğuna gitsin.
Keşif takımı arama taraması yapsın, lideri iş hanına ayrılsın.
Kameralı İHA doğu yağmur bahçesine gidip fotoğraf çeksin.
Takım lideri batı koruluğuna, diğer üyeler doğu spor alanına gitsin.
Saha koşullarına göre uygun iki farklı İHA’yı bağımsız görevlendir: biri Kuzey Depoya, diğeri Trafo Merkezine gitsin.
```

Daha kapsamlı komut örnekleri için `docs/ORNEK_PROMPT_HAVUZU.md` dosyasına bakın.

## Operasyon Panelleri

- **Karar:** karar durumu, aktör kapsamı, rota ve risk özeti.
- **Kriz:** motor, GPS, sensör, payload ve lider kaybı olayları; lider devri ve korumalı dönüş sonucu.
- **Ekipler:** alt takım, üst ekip, koordinatör, lider ve formasyon yönetimi.
- **Sertifika:** bekleyen onaylar, görev sertifikaları ve replay sonucu.
- **Görev Grafiği:** DSL adımları, aktör, hedef, payload ve rollback davranışı.
- **Batarya:** İHA bazlı batarya, dönüş maliyeti, emniyet rezervi ve kullanılabilir görev payı.

## CLI Komutları

```bash
iha status
iha preview --parser qwen "İHA-02 markete gidip fotoğraf çeksin"
iha ask --parser qwen "İHA-02 10 metreye kalk"
iha confirm <confirmation_id>
iha replay <certificate_id>
```

`preview` telemetri, sürü, grup, payload, log ve bekleyen onay state’ini değiştirmez. `ask`, güvenli kabul edilen görevi uygular; onay gerektiren durumda token döndürür.

## Testler

Deterministik regresyon:

```bash
pytest -q
iha run-scenarios
iha run-actor-selector-scenarios
iha run-stress-scenarios
iha run-audit-edge-scenarios
iha run-prompt-suite --parser rule
iha run-failure-scenarios --parser rule
iha run-reliability-lab --parser rule
iha run-fidelity-check --parser rule
```

Excel havuzu sağlanırsa:

```bash
iha run-excel-prompt-suite --input /dosya/yolu/prompt_havuzu.xlsx --parser rule
```

## Sorun Giderme

| Belirti | Kontrol | Çözüm |
|---|---|---|
| Parser yapılandırması hatası | `.env` içindeki Qwen anahtarı | `QWEN_API_KEY` veya `DASHSCOPE_API_KEY` değerini doğrulayın. |
| Port kullanımda | `curl http://127.0.0.1:8000/health` | `--port 8010` gibi boş bir port kullanın. |
| Qwen yanıt vermiyor | Ağ, kota veya model erişimi | Yedek model zincirini kontrol edin; testte `--parser rule` kullanın. |
| Onay bekliyor | Karar/Sertifika paneli | Arayüzden onaylayın veya `iha confirm <id>` çalıştırın. |
| Eski çalışma state’i | `data/` klasörü | `iha reset` ile ana simülasyonu sıfırlayın. |

İlk kullanımda `data/` ve `logs/` çalışma klasörleri otomatik oluşturulur.
