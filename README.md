# İHA Pilot Asistanı

> **Yapay Zeka Uzmanlık Programı Bitirme Projesi**

İHA Pilot Asistanı; doğal dille verilen görevleri güvenli, açıklanabilir ve
doğrulanabilir İHA görev planlarına dönüştüren bir simülasyon uygulamasıdır.
Tekil İHA, takım ve üst ekip kapsamındaki görevleri 2B/3B operasyon sahasında
gösterir; rota, bina/engel, hassas alan, batarya, arıza, görev yükü ve liderlik
kararlarını deterministik emniyet katmanından geçirir.

![İHA görev kontrol masası](docs/assets/github/operasyon-konsolu.png)

## Uygulama Amacı

Amaç, büyük dil modeliyle yorumlanan doğal dil komutlarının tek başına doğrudan
uçuş kararı vermediği; görev kapsamı, emniyet sözleşmesi, rota ve aktör
doğrulamasıyla güvenli biçimde yürütüldüğü bir İHA görev asistanı mimarisi
sunmaktır. Proje; doğal dil, simülasyon, sürü koordinasyonu ve açıklanabilir
karar desteğini tek bir web uygulamasında birleştirir.

```mermaid
flowchart LR
    A["Türkçe komut"] --> B["Qwen Cloud intent"]
    B --> C["Mission DSL"]
    C --> D["Deterministik guard"]
    D --> E{"Emniyet kararı"}
    E -->|"Kabul"| F["Simülasyon ve UI"]
    E -->|"Onay"| G["Confirmation token"]
    E -->|"Red / netleştirme"| H["Karar kartı ve alternatif"]
    F --> I["Telemetri, 2B/3B saha, sertifika ve replay"]
```

## Öne Çıkan Kabiliyetler

- **Qwen Cloud destekli doğal dil:** Türkçe komutlar, yazım varyasyonları ve
  çok adımlı görev ifadeleri görev planına dönüştürülür.
- **Aktör kapsamı sözleşmesi:** Açıkça adı geçen İHA yalnız kendisini etkiler;
  grup, alt takım, üst ekip ve koordinatör kapsamı ayrı doğrulanır.
- **Görev DSL'i ve transaction:** Görev; aktör, hedef, rota, hız, payload,
  bağımlılık, hata ve rollback politikalarıyla adımlara ayrılır.
- **Rota ve engel farkındalığı:** Bina yüksekliği, güvenli irtifa, standoff,
  hassas alan tamponu ve gerekirse rota onarımı değerlendirilir.
- **Enerji ve arıza dayanıklılığı:** Eve dönüş marjı; konum, irtifa, payload ve
  dönüş maliyetine göre hesaplanır. Kritik üye ayrılır, lider/koordinatör
  arızasında yedek seçim yapılır.
- **Sürü ve hiyerarşik ekipler:** Formasyon, boid davranışı, bağımsız üye,
  takım lideri, üst ekip koordinatörü ve ana lider ayrımı desteklenir.
- **Payload görevleri:** Fotoğraf, video, termal, gimbal, haritalama, röle,
  kargo, tarım ve inceleme görevleri uygun İHA kabiliyetiyle eşleştirilir.
- **Açıklanabilirlik:** Karar kartı; kural kontrollerini, risk gerekçesini,
  etkilenen aktörleri, güvenli alternatifi, sertifikayı ve replay sonucunu
  gösterir.

## Arayüzden Örnekler

| Ekip ayrılması ve rota kapsamı | Batarya krizi ve korumalı dönüş |
| --- | --- |
| ![Alt takım ve bağımsız görev](docs/assets/github/ekip-ayrilmasi.png) | ![Batarya krizi görünümü](docs/assets/github/batarya-krizi.png) |

## Teknoloji

- Python 3.12+, FastAPI ve Uvicorn
- Vanilla JavaScript, HTML/CSS ve yerel Three.js
- Qwen Cloud API ile model seçimi ve fallback zinciri
- Pydantic veri modelleri, YAML emniyet sözleşmesi ve JSONL kanıt kayıtları
- Pytest, CLI senaryoları ve tarayıcı tabanlı UI doğrulama

## Hızlı Başlangıç

**Gereksinimler:** Python 3.12+, Qwen Cloud erişimi, internet bağlantısı ve
güncel bir masaüstü tarayıcı. Uygulama macOS, Ubuntu/Linux ve Windows'ta
çalışır; yerel model kurulumu gerektirmez.

```bash
git clone https://github.com/tunayalc/iha-asistan.git
cd iha-asistan
cp .env.example .env
```

`.env` dosyasında Qwen Cloud API anahtarınızı girin. Anahtarlar depoya
eklenmez.

macOS / Linux:

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.lock
python -m pip install -e .
iha web --parser qwen
```

Windows PowerShell:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.lock
python -m pip install -e .
iha web --parser qwen
```

Tarayıcıdan `http://127.0.0.1:8000` adresini açın.

## Örnek Komutlar

```text
İHA-02 10 metreye kalkıp batı koruluğuna gitsin.
Keşif takımı V formasyonunda doğu yağmur bahçesine 5 m/sn hızla ilerlesin.
Kameralı ve bataryası yeterli İHA marketin üst seviyesine gidip fotoğraf çeksin.
Lider arızalanırsa takım içinden en uygun yedek lideri seç.
```

## Doğrulama

```bash
curl http://127.0.0.1:8000/health
iha preview --parser qwen "Mevcut durumu göster"
pytest -q
iha run-scenarios
```

Deterministik test koşuları için `--parser rule` kullanılabilir. Normal
uygulama modu Qwen Cloud'dur.

## Dokümantasyon

- [Ayrıntılı kurulum ve çalıştırma](docs/KURULUM_VE_CALISTIRMA.md)
- [Örnek prompt havuzu](docs/ORNEK_PROMPT_HAVUZU.md)
- [Test doğrulama özeti](docs/TEST_DOGRULAMA.md)
- [Proje durumu ve özgün katkılar](docs/PROJE_DURUM_VE_OZGUNLUK_RAPORU.md)
- [Final proje raporu (PDF)](docs/IHA_Pilot_Asistani_Final_Rapor.pdf)

## Proje Yapısı

```text
configs/        Emniyet sözleşmesi profilleri
src/            FastAPI, simülasyon, parser, safety, sürü ve arayüz
tests/          Birim, API ve davranış testleri
docs/           Kurulum, prompt havuzu, doğrulama ve raporlar
scripts/        Teslim, kanıt ve opsiyonel PDF rapor üretim yardımcıları
```

Bu açık kaynak kopyaya API anahtarları, çalışma kayıtları, geçici kanıtlar ve
video dosyaları dahil edilmez.
