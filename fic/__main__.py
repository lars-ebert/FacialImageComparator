"""Startet die Desktopanwendung und unterstützt eingefrorene Arbeitsprozesse."""

from multiprocessing import freeze_support


if __name__ == "__main__":
    freeze_support()
    from fic.gui import main

    raise SystemExit(main())
