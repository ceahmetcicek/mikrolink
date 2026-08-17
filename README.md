# ? AEDAÞ & MEDAÞ & OEDAÞ Kesinti ve Arýza Takip Sistemi (v6)

Elektrik daðýtým bölgelerindeki (AEDAÞ, MEDAÞ, OEDAÞ) planlý kesintileri ve anlýk arýzalarý takip eden, canlý OWS alarmlarýný Excel verileriyle eþleþtiren ve Huawei MML komutlarý (`DSP UPEU`) ile saha Akü / Giriþ voltajlarýný anlýk sorgulayan masaüstü uygulamasý.

---

## ? Öne Çýkan Özellikler

- ?? **Planlý Kesinti & Arýza Takibi:** Antalya, Burdur, Isparta (AEDAÞ), Konya, Aksaray (MEDAÞ) ve Afyonkarahisar (OEDAÞ) bölgeleri için kesinti verilerini otomatik toplar.
- ?? **Canlý Sistem (OWS) Entegrasyonu:** Chrome CDP (Chrome DevTools Protocol) üzerinden canlý OWS alarmlarýný arka planda otomatik çeker.
- ? **Otomatik MML Voltaj Sorgulama:** 
  - Tekli veya **Toplu MML** butonu ile canlý sistemdeki enerjisiz sahalara sýrayla `DSP UPEU` komutunu gönderir.
  - Alýnan `Input Voltage` (giriþ voltajý) bilgisini doðrudan arayüzdeki ilgili sahanýn yanýnda canlý rozet olarak gösterir.
  - Yanýt vermeyen (KEÝSK) sahalarda zaman aþýmý korumasý ile duraksamadan bir sonraki sahaya geçer.
- ? **Saha Takip Listesi & Notlar:** Önemli sahalarý yýldýza basarak takibe alabilir, sýralayabilir ve özel not/bayrak ekleyebilirsiniz.
- ?? **OCR Büyüteç & Saha Eþleþtirme:** Görsellerden veya ekran görüntülerinden saha isimlerini otomatik algýlar, Excel listesiyle akýllý eþleþtirme yapar.
- ?? **Excel Raporlama:** Seçilen tarih ve bölgelere ait kesintileri tek týkla Excel formatýnda dýþa aktarýr.

---

## ??? Kurulum ve Çalýþtýrma

### 1. Gereksinimler
- **Python 3.10+**
- Google Chrome Browser (MML otomasyonu ve OWS baðlantýsý için)

### 2. Baðýmlýlýklarýn Yüklenmesi
```bash
pip install -r requirements.txt
```

### 3. Uygulamayý Çalýþtýrma
```bash
python app.py
```

---

## ?? PyInstaller ile EXE Derleme

Uygulamayý tek bir `.exe` dosyasý haline getirmek için:

```bash
pyinstaller --onefile --noconsole --add-data "index.html;." --add-data "src;src" --name KesintivAriza_v6 app.py
```

Derlenen uygulama `dist/KesintivAriza_v6.exe` konumunda oluþacaktýr.

---

## ?? Proje Yapýsý

```
.
+¦¦ app.py               # Main Python / PyWebView API & MML otomasyon mantýðý
+¦¦ index.html           # Arayüz (HTML/JS) ve UI bileþenleri
+¦¦ src/
-   L¦¦ style.css        # Arayüz CSS stil dosyasý
+¦¦ KesintiTakip.vbs     # Arka planda sessiz baþlatýcý script
+¦¦ requirements.txt     # Python baðýmlýlýk listesi
L¦¦ README.md            # Proje dokümantasyonu
```

