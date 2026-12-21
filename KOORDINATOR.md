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

```bash
cd ~/Desktop/SponsorMail
.venv/bin/python -m pytest              # testler geçmeli
# sponsormail/__init__.py içindeki __version__ değerini artır (ör. 1.0.1)
git add -A && git commit -m "Sürüm 1.0.1: ..."
git tag v1.0.1
git push origin main v1.0.1
```

GitHub Actions Windows, Mac ve Linux sürümlerini 10 dakika kadar içinde derler ve Releases'a yükler.
Durumu deponun **Actions** sekmesinden izleyebilirsin. Bittiğinde üyelere "kurulum satırını tekrar
çalıştırın" demen yeterli.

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
