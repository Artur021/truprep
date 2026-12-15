"""Командная строка: python -m truprep <команда> ...

    info    <файл.wza>          сводка по платформе
    check   <файл.wza>          перечитать и записать заново, проверить совпадение байт в байт
    prepare <папка или STL...> [-o Slices.WZA]
                                рассчитать платформу целиком: ориентация, поддержки,
                                раскладка, нарезка; рядом пишется *_Placement.xml
"""
import json
import sys

from .wza import WZA


def main(argv: list[str]) -> int:
    if len(argv) < 2 or argv[0] not in ("info", "check", "prepare"):
        print(__doc__)
        return 2
    if argv[0] == "prepare":
        return _prepare(argv[1:])
    cmd, path = argv[0], argv[1]
    with open(path, "rb") as f:
        data = f.read()
    w = WZA.from_bytes(data)
    if cmd == "info":
        s = w.summary()
        exp = s.pop("exposure")
        print(json.dumps(s, ensure_ascii=False, indent=2))
        print("Экспозиция (тип, геометрия G, скорость мм/с, мощность Вт, фокус): шт., длина мм")
        for k, v in exp.items():
            print(f"  {k}: {v['count']}, {v['length_mm']:.0f}")
    else:
        same = w.to_bytes() == data
        print("OK: файл совпадает байт в байт" if same else "ОШИБКА: перезапись отличается")
        return 0 if same else 1
    return 0


def _prepare(args: list[str]) -> int:
    from pathlib import Path
    from .pipeline import Job, prepare, write_platform
    out = None
    if "-o" in args:
        k = args.index("-o")
        out = Path(args[k + 1])
        args = args[:k] + args[k + 2:]
    stls: list[Path] = []
    for a in args:
        p = Path(a)
        stls += sorted(p.glob("*.stl")) + sorted(p.glob("*.STL")) if p.is_dir() else [p]
    if not stls:
        print("Не найдено ни одного STL")
        return 2
    out = out or (Path(args[0]) if Path(args[0]).is_dir() else Path(args[0]).parent) / "truprep_Slices.WZA"
    job = Job(stls)
    plat = prepare(job)
    write_platform(plat, out, job, job_name=out.parent.name)
    if plat.failed:
        print("НЕ ПОМЕСТИЛИСЬ:", ", ".join(plat.failed))
    print(f"готово: {out} ({len(plat.parts)} деталей, {plat.n_layers} слоёв)")
    return 1 if plat.failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
