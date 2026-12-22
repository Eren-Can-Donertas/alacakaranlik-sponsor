# Alacakaranlık Sponsor

TOBB ETÜ Alacakaranlık İHA Takımı'nın sponsorluk maili uygulaması. Ortak sponsor listesinden **sana atanan
firmaları** açar, her firmaya ZİFİR projemizi anlatan ve firmaya özel talebi içeren bir mail hazırlar.
Sen okuyup onaylayınca maili kendi adresinden gönderir. Gelen yanıtları da takip eder.

- Takımın ortak adresi **alacakaranlik.iha@gmail.com** her mailde otomatik olarak CC'ye eklenir.
- Başka bir takım arkadaşına atanmış firmaya mail atamazsın. Böylece aynı firmaya iki kişi yazmaz.
- Senin onayın olmadan hiçbir mail gitmez.

---

## Kurulum (tek satır, 2 dakika)

### Windows

1. Klavyede **Windows tuşu + R**'ye bas (küçük bir "Çalıştır" kutusu açılır).
2. Aşağıdaki satırı kopyalayıp kutuya yapıştır, **Enter**'a bas:

   ```
   powershell -ExecutionPolicy Bypass -c "irm https://raw.githubusercontent.com/Eren-Can-Donertas/alacakaranlik-sponsor/main/kur.ps1 | iex"
   ```

3. Mavi bir pencere açılır, program iner ve kendiliğinden açılır. Masaüstünde
   **Alacakaranlik Sponsor** simgesi oluşur; sonraki seferlerde ona tıklaman yeterli.

### Mac (M1 / M2 / M3 / M4)

1. **Cmd + Boşluk**'a bas, `Terminal` yaz, Enter.
2. Aşağıdaki satırı yapıştır, **Enter**'a bas:

   ```
   curl -fsSL https://raw.githubusercontent.com/Eren-Can-Donertas/alacakaranlik-sponsor/main/kur.sh | bash
   ```

3. Program açılır; masaüstünde ve `Uygulamalar` klasöründe **Alacakaranlık Sponsor** olur.

### Linux

Terminal'e aynı satırı yapıştır (Mac ile aynı):

```
curl -fsSL https://raw.githubusercontent.com/Eren-Can-Donertas/alacakaranlik-sponsor/main/kur.sh | bash
```

### Güncelleme

Aynı satırı tekrar çalıştır. Programın yeni sürümü gelir; firmaların, taslakların ve gönderdiğin mailler
**silinmez**. Önce programı kapat.

Kurulum satırı paketi indirdikten sonra **SHA-256 değerini** sürümle yayınlanan listeyle karşılaştırır, paketi
ayrı bir klasörde açıp doğrular ve eski sürümü ancak bundan sonra değiştirir. İndirme yarıda kalırsa, paket
bozuksa veya disk doluysa eski sürüm olduğu gibi kalır. Bir önceki güncelleme yarıda kesildiyse satır ilk iş
eski çalışır sürümü geri koyar.

### Komut çalıştırmadan kurmak (isteyenler için)

İnternetten inen bir komutu doğrudan çalıştırmak istemiyorsan:

1. <https://github.com/Eren-Can-Donertas/alacakaranlik-sponsor/releases/latest> sayfasından kendi sistemine
   uygun paketi (`…-windows.zip`, `…-macos.zip`, `…-linux.tar.gz`) ve `SHA256SUMS.txt` dosyasını indir.
2. Paketin SHA-256 değerini hesapla ve `SHA256SUMS.txt` içindekiyle karşılaştır:
   - Windows (PowerShell): `Get-FileHash AlacakaranlikSponsor-windows.zip -Algorithm SHA256`
   - Mac: `shasum -a 256 AlacakaranlikSponsor-macos.zip` · Linux: `sha256sum AlacakaranlikSponsor-linux.tar.gz`
3. İstersen paketin bu depodaki GitHub Actions tarafından üretildiğini de doğrula (GitHub CLI gerekir):
   `gh attestation verify AlacakaranlikSponsor-windows.zip --repo Eren-Can-Donertas/alacakaranlik-sponsor`
4. Paketi aç: Windows'ta `AlacakaranlikSponsor` klasörünü `%LOCALAPPDATA%\Programs\` altına koy ve içindeki
   `AlacakaranlikSponsor.exe`'yi çalıştır. Kurulum betikleri (`kur.ps1`, `kur.sh`) de aynı sayfada; indirip
   okuduktan sonra yerel olarak çalıştırabilirsin.

---

## İlk açılış

Program üç şey sorar:

| Alan | Ne yazmalı |
|---|---|
| Adın soyadın | Ortak listedeki **Sorumlu / Görevli ekip üyesi** kolonunda adın nasıl yazıyorsa öyle (ör. listede "Deniz" yazıyorsa "Deniz Yılmaz") |
| Ekibin | Bilgisayar, Elektrik-Elektronik, Mekanik veya Genel Sponsorluk |
| E-posta adresin | Mailleri göndereceğin adres. Sunucu ayarları adresten otomatik bulunur. |

Sonra şifren sorulur. Şifre **hiçbir yere kaydedilmez**, programı her açtığında yeniden sorulur.

- **ETÜ adresi** (`@etu.edu.tr`): UBS/Webmail şifren.
- **Gmail**: normal şifren çalışmaz, bir kerelik **uygulama şifresi** alman gerekir:
  1. Google hesabında 2 adımlı doğrulama açık olmalı.
  2. <https://myaccount.google.com/apppasswords> adresine gir, ad olarak `Sponsor` yaz, **Oluştur**'a bas.
  3. Çıkan 16 harfli şifreyi programa yapıştır.

Bağlantıyı denemek için: **Ayarlar → Posta hesabı → Kaydet ve bağlantıyı sına**. Bu deneme mail göndermez.

---

## Kullanım (4 adım)

1. **Firmalar → Listeyi yükle**: koordinatörün paylaştığı sponsor listesini (Excel/CSV) seç.
   "Kimin firmaları" kutusunda adının yanında **← sen** yazar. **İçe aktar**'a bas.
2. Tablodan firmaları seç (Ctrl/Cmd ile birden çok) → **Seçilenlere İLK MAİL taslağı hazırla**.
3. **Taslaklar** ekranında her maili oku, gerekirse düzelt.
   - Proje dosyasını eklemek için: **Dosya ekle…** → PDF'i seç → listede işaretle.
   - Hepsini seç → **Seçilenleri önizle ve ONAYLA** → **Onaylıları KUYRUĞA ekle**.
4. **Gönderim kuyruğu → Başlat**. Mailler spam'e düşmesin diye dakikada bir gider. Bitene kadar
   **program açık kalmalı**; kapatırsan bir sonraki açılışta kaldığı yerden devam eder.

Firmalar yanıt verince **Gelen yanıtlar** ekranına düşer. Oradan yanıtın türünü (bilgi istedi, olumlu,
olumsuz, sponsor oldu…) işaretleyebilir ve yanıt taslağı hazırlayabilirsin. Bir firmanın durumunu
elle değiştirmek için **Firmalar** ekranında firmayı seçip sağdaki paneli kullan.

**Liste güncellenince** (koordinatör yeni sürüm paylaşınca): **Firmalar → Listeyi güncelle**.

**Koordinatöre durum göndermek için**: **Firmalar → Durumumu dışa aktar** ile oluşan Excel'i gönder.
Kolon adları ortak listeyle aynıdır.

Hazırlanan mailin şablonu takımın ortak metnidir. Kendine özel bir metin istersen **Ayarlar → Şablonlar**
ekranında düzenleyip kaydet; senin için ayrı bir kopya oluşur.

---

## Sorun giderme

| Belirti | Ne yapmalı |
|---|---|
| "Bu listede sana atanmış firma bulunamadı" | **Ayarlar → Ben** ekranındaki adın, listedeki Sorumlu kolonundaki yazımla aynı mı? Değilse koordinatörden sana firma atamasını iste. |
| "Bu firma 'X' kişisine atanmış" | O firmaya başka biri yazacak. Gerçekten senin yazman gerekiyorsa koordinatöre sor. |
| Bağlantı testinde "Kimlik doğrulama ❌" | Gmail'de uygulama şifresi mi kullandın? ETÜ'de UBS şifresi doğru mu? |
| Kuyruk "Kota/politika engeli" ile durdu | Sağlayıcı geçici bir sınır koydu. Biraz bekle, sonra **Devam**. |
| Windows'ta kurulum satırı hata verdi | İnternet bağlantını kontrol et. Ekranın fotoğrafını koordinatöre gönder. |
| Linux'ta program açılmıyor | Terminal'de `sudo apt install libxcb-cursor0` çalıştır. |

**Kaydet:** Firmalar ekranında bir alanı değiştirince panelde "● Kaydedilmemiş değişiklik var" yazar. Kaydet'e
basınca "✓ Kaydedildi" görürsün. Kaydetmeden başka firmaya geçmek veya programı kapatmak istersen program sorar.

**Yedekten geri yükleme:** Ayarlar → Yedek ve veri klasörü → yedeği seç → **Seçili yedeği geri yükle…** Önce yedek
baştan sona doğrulanır ve neyin değişeceği (şu an kaç firma var, yedekte kaç firma var) gösterilir. Onay verirsen
mevcut durumun yedeği alınır, sonra geri yükleme yapılır. Bir adım başarısız olursa mevcut verilerin değişmez.

Veriler şu klasörde durur: Windows `%APPDATA%\AlacakaranlikSponsor`, Mac
`~/Library/Application Support/AlacakaranlikSponsor`, Linux `~/.local/share/AlacakaranlikSponsor`.
**Ayarlar → Yedek ve veri klasörü** ekranından tek tıkla yedek alınabilir.
