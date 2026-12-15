"""Точка входа для .exe: запускает окно программы."""
import multiprocessing

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from truprep.app.server import main
    main()
