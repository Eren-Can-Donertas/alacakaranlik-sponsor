"""PyInstaller giriş noktası (paketlenmiş uygulama bunu çalıştırır)."""
import sys

from sponsormail.__main__ import main

if __name__ == "__main__":
    sys.exit(main())
