# Koordinatör notları

Bu dosya, listeyi yöneten ve programın yeni sürümünü yayınlayan kişi içindir. Takım üyelerinin
okuması gereken her şey [README.md](README.md)'de.

## Ortak sponsor listesi nasıl olmalı?

Program kolonları adlarından tanır. Başlık satırı ilk satırda olmak zorunda değildir; üstte başlık ve
açıklama satırları olabilir. Çok sayfalı Excel'de en uygun sayfa otomatik seçilir. Tanınan kolon adları
(büyük/küçük harf, Türkçe karakter ve noktalama farkı önemsiz):

| Bilgi | Tanınan kolon adları (örnek) | Notlar |
|---|---|---|
| Firma | `Şirket / kurum`, `Firma`, `Kurum` | |
| E-posta | `Kurumsal e-posta`, `E-posta`, `Kaynak e-posta`, `Resmî kanal` | Boşsa firma alınır ama mail atılamaz |
| **Sorumlu** | `Görevli ekip üyesi`, `Sorumlu` | **Aynı firmaya iki kişinin yazmasını bu kolon önler** |
| Somut talep | `Somut sponsorluk talebi`, `Somut talep / yaklaşım`, `Somut talep / miktar` | Mailde "Sizinle özellikle şu konuda iş birliği yapmak isteriz:" cümlesinden sonra aynen yazılır |
| İlgili ekip | `İlgili ekip`, `Atanan ekip` | Talep boşsa bu ekibin genel ihtiyacı yazılır |
| Öncelik | `Öncelik`, `Kaynak önceliği` | `P1/P2/P3` veya `Yüksek/Orta/Düşük`; P1'ler listede üstte görünür |
| Durum | `İletişim durumu`, `Durum` | `Araştırıldı` = henüz yazılmadı; `İlk temas gönderildi` / `Yanıt bekliyor` = yazıldı (tekrar yazılmaz); `Olumsuz`, `Yeniden yazma` vb. |
| Son temas | `Son temas tarihi`, `İlk temas tarihi` | Dolu olan firmaya "ilk mail" atılmaz |
| Yetkili adı | `Yetkili`, `İlgili kişi` | Varsa hitap "Sayın Ayşe Demir," olur, yoksa "Sayın Yetkili," |
| Dil | `Dil` | `en` yazılırsa İngilizce şablon kullanılır |

**Sorumlu kolonu için kurallar:**
- Kişinin ilk adını yazmak yeterlidir (`Deniz`). Program bunu, üyenin programa girdiği "Deniz Yılmaz" adıyla eşleştirir.
- Takımda aynı ilk ada sahip iki kişi varsa soyadının baş harfini de ekle (`Deniz Y.`, `Deniz K.`).
- Bir firmayı iki kişiye birlikte vermek için virgül kullan (`Deniz, Enes`). İkisi de yazabilir.
- Boş bırakılan firmaya herkes yazabilir. Üyeler varsayılan olarak yalnız kendi firmalarını içe aktarır.

**Firmaya özel talebi düzgün yazmak:** Talep metni mailde aynen geçer. Kısa, tek cümlelik ve somut olsun.
Örnek: `PCB üretimi ve elektronik komponent desteği`. `Ankara firma keşif kaynağı; şirket değil` gibi iç
notlar mailde garip durur; bu tür notlar `Not` kolonunda kalmalı.

## Takip

- Her giden mail **alacakaranlik.iha@gmail.com** adresine CC olarak düşer. Firma "Tümünü yanıtla" derse
  yanıtı da oraya gelir. Bu kutuyu tarayarak (GPT ile ya da elle) ortak listeyi güncelleyebilirsin.
- Bütün maillerin konusu aynı kalıptadır, bu sayede Gmail'de kolay süzülür:
  `Sponsorluk ve İş Birliği Talebi — TOBB ETÜ Alacakaranlık İHA Takımı (ZİFİR)`.
- Üyeler **Durumumu dışa aktar** ile Excel gönderebilir. Kolon adları ortak listeyle aynıdır, kopyala-yapıştır
  yeterli.

## Mail metnini veya takım bilgilerini değiştirmek

- Takım bilgileri (ad, web, Instagram, CC adresi, yarışmalar): `sponsormail/team.py`
- Şablon metinleri (ilk mail, hatırlatma, yanıt; TR ve EN): `sponsormail/compose.py` içinde `BUILTIN_TEMPLATES`
- Ekiplerin genel talep cümleleri (talep boşsa): `sponsormail/team.py` içinde `EKIPLER`

Yeni sürüm yayınlanıp üyeler kurulum satırını yeniden çalıştırınca bu metinler herkeste güncellenir.
Üyelerin kendi düzenlediği şablon kopyalarına dokunulmaz.

## Yeni sürüm yayınlamak

Geliştirme ayrı bir dalda yapılır. Her gönderimde **Testler** iş akışı Windows, macOS ve Linux'ta çalışır ve her
platformun sonucunu ayrı gösterir. main'e birleştirmeden önce üçünün de yeşil olması gerekir.

```bash
cd ~/Desktop/SponsorMail
.venv/bin/python -m pytest              # yerelde testler geçmeli
# sponsormail/__init__.py içindeki __version__ değerini artır (ör. 1.0.2)
git switch main && git merge --no-ff <dal>   # ya da GitHub'da PR'ı birleştir
git tag v1.0.2
git push origin main v1.0.2
```

Etiket gönderilince **Paketle** iş akışı:

1. etiketin `__version__` ile aynı olduğunu denetler (farklıysa durur),
2. üç platformda bütün testleri çalıştırır (biri başarısızsa yayın yapılmaz),
3. paketleri oluşturur ve her birini kendi platformunda `--self-test` ile açıp doğrular,
4. paketleri, kurulum betiklerini ve `SHA256SUMS.txt`'yi Releases'a yükler, GitHub kaynak kanıtı (attestation) üretir.

Bittiğinde üyelere "kurulum satırını tekrar çalıştırın" demen yeterli. Kurulum betikleri `SHA256SUMS.txt`
olmayan bir sürümü kurmaz.

**Sıralama notu:** main'deki `kur.ps1` / `kur.sh` doğrudan kullanıcıya gittiği için birleştirme ile etiketi aynı anda
gönder. Arada kalan birkaç dakikada kurulum denenirse betik güvenli şekilde durur ("Doğrulama dosyası…") ve eski
sürüme dokunmaz.

## Geri dönüş planı

- **Kullanıcı tarafı:** Güncelleme başarısız olursa eski sürüm zaten yerinde kalır. Yeni sürümde sorun çıkarsa
  önceki sürüme dönmek için Releases'tan eski sürümün paketini elle kur (README → "Komut çalıştırmadan kurmak").
  v1.0.1 ve sonrası için kurulum betiği `ALACAKARANLIK_TAG=v1.0.1` gibi bir etiketle de çalıştırılabilir; **v1.0.0
  bu yolla kurulamaz** (o sürümde SHA256SUMS.txt ve surum.txt yok, betik bilerek reddeder), elle kurulmalıdır.
- **Veri tarafı:** Veritabanı ilk kez yeni bir şemaya geçerken `yedekler/migration_oncesi_v*_*.sqlite3` kopyası
  alınır. v1.0.1 şemayı değiştirmez (v3'te kalır), yani v1.0.0'a dönüşte veri uyumludur. Daha yeni bir şemayla
  yazılmış veriyi eski sürüm açmaz ve hiçbir şeyi değiştirmeden uyarır.
  **Dikkat:** v1.0.1 ve sonrasının aldığı yedekler (`manifest.json` içerir) v1.0.0 tarafından geri yüklenemez; v1.0.0
  bunları "beklenmeyen yol" diye reddeder. v1.0.0'a dönülürse yalnız v1.0.0 ile alınmış yedekler geri yüklenebilir
  (veritabanının kendisi iki sürümde de açılır).
- **Depo tarafı:** Sorunlu bir sürümü Releases'ta "pre-release" yap ya da sil; `releases/latest` bir önceki
  sürümü göstermeye başlar. main'deki birleştirmeyi `git revert -m 1 <birleştirme-commit>` ile geri al.

## Geliştirme

```bash
./start.sh            # kaynak koddan çalıştır (ilk seferde .venv kurar)
./start.sh --demo     # demo modu: ayrı veritabanı, sahte gönderim, örnek liste ve yanıtlar
.venv/bin/python -m pytest
.venv/bin/python -m PyInstaller --noconfirm paketleme/AlacakaranlikSponsor.spec   # yerel paket (dist/)
```

Demo modunda örnek liste `<veri klasörü>/demo/demo_ornekler/demo_firmalar.csv` dosyasıdır ve "Deniz Yılmaz"
adına atanmış firmalar içerir. Yerel AI (Ollama) desteği kodda duruyor ama varsayılan olarak gizli;
`SPONSORMAIL_AI=1` ile açılır.

Güvenlik açısından değişmeyenler: şifre hiçbir yere yazılmaz; onaylanan metin değişirse onay düşer;
bağlantı gönderim sırasında koparsa mail otomatik olarak yeniden gönderilmez ("sonuç belirsiz" olarak işaretlenir);
gelen kutusu salt okunur okunur.
