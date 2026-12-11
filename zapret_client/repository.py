"""Discover configurations and invalidate saved metrics when inputs change."""

from dataclasses import dataclass
import hashlib
import re
from pathlib import Path


ENGINE_NAMES = ("winws.exe", "winws2.exe")
ENGINE_LAUNCH = re.compile(rb'^[ \t]*@?start\b[^\r\n]*?"(?:%BIN%|[^"\r\n]*[\\/])?(winws2?\.exe)"',
                           re.IGNORECASE | re.MULTILINE)


class ClientError(Exception):
    """An actionable error suitable for display to the user."""


def natural_key(value: str) -> str:
    return re.sub(r"\d+", lambda match: match[0].zfill(8), value.casefold())


def validate_shell_path(path: Path) -> None:
    # Upstream batches use CALL, delayed expansion and unquoted path fragments.
    # Reject characters their own implementation cannot safely round-trip.
    if any(c in str(path) for c in '\r\n"% !&|<>^'.replace(" ", "")):
        raise ClientError("Путь содержит символы, небезопасные для upstream .bat (% ! & | < > ^). "
                          "Перенесите сборку, например, в C:\\zapret. Пробелы допустимы.")


@dataclass(frozen=True)
class Config:
    path: Path
    fingerprint: str
    engine_name: str | None

    @property
    def name(self) -> str:
        return self.path.name


class Repository:
    def __init__(self, root: Path | str):
        self.root = Path(root).expanduser().resolve()
        if not self.root.is_dir() or not (self.root / "service.bat").is_file():
            raise ClientError("Выберите распакованную папку zapret с service.bat и general*.bat.")
        self.service = self.root / "service.bat"
        self.test_script = self.root / "utils" / "test zapret.ps1"
        self.configs: list[Config] = []
        self.refresh()

    @property
    def key(self) -> str:
        return hashlib.sha256(str(self.root).casefold().encode()).hexdigest()

    @property
    def version(self) -> str:
        match = re.search(r'LOCAL_VERSION=([^"\r\n]+)', self.service.read_text(encoding="utf-8-sig", errors="replace"))
        return match[1] if match else "неизвестна"

    def refresh(self) -> None:
        paths = [p for p in self.root.iterdir() if p.is_file()
                 and p.name.lower().startswith("general") and p.suffix.lower() == ".bat"]
        if not paths:
            raise ClientError("В этой папке нет general*.bat.")
        shared = hashlib.sha256()
        inputs = [self.service]
        for folder in ("lists", "bin", "utils", "lua"):
            base = self.root / folder
            if base.exists():
                inputs.extend(p for p in base.rglob("*") if p.is_file()
                              and "test results" not in p.relative_to(base).parts
                              and p.suffix.lower() in (".txt", ".bin", ".enabled", ".disabled", ".exe", ".dll", ".sys", ".lua"))
        for path in sorted(set(inputs)):
            if path.is_file():
                shared.update(str(path.relative_to(self.root)).encode())
                if path.suffix.lower() in (".exe", ".dll", ".sys"):
                    info = path.stat()
                    shared.update(f"{info.st_size}:{info.st_mtime_ns}".encode())
                else:
                    shared.update(path.read_bytes())
        configs = []
        for path in sorted(paths, key=lambda p: natural_key(p.name)):
            script = path.read_bytes()
            launch = ENGINE_LAUNCH.search(script)
            engine_name = launch[1].decode("ascii").lower() if launch else None
            fingerprint = hashlib.sha256(shared.digest() + script).hexdigest()
            configs.append(Config(path, fingerprint, engine_name))
        self.configs = configs

    def get(self, name: str) -> Config:
        for config in self.configs:
            if config.name.casefold() == name.casefold():
                if config.path.resolve().parent != self.root:
                    raise ClientError("Конфигурация ссылается за пределы выбранной папки.")
                return config
        raise ClientError("Выбранный батник больше не существует. Обновите список.")

    def executable_for(self, config: Config) -> Path:
        # Official BATs name the engine explicitly. Older custom wrappers may not.
        candidates = (config.engine_name,) if config.engine_name else ENGINE_NAMES
        bin_path = self.root / "bin"
        for name in candidates:
            path = bin_path / name
            if path.is_file():
                return path
        expected = " или ".join(f"bin\\{name}" for name in candidates)
        raise ClientError(f"{config.name}: не найден {expected}. Нужна полностью распакованная сборка zapret.")

    def validate_run(self, name: str | None = None) -> None:
        validate_shell_path(self.root)
        if not (self.root / "lists").is_dir():
            raise ClientError("Не найдена папка lists.")
        names = [name] if name else [config.name for config in self.configs]
        for config_name in names:
            config = self.get(config_name)
            validate_shell_path(config.path)
            if self.executable_for(config).name == "winws2.exe" and not (self.root / "lua").is_dir():
                raise ClientError("Не найдена папка lua со скриптами для winws2.exe.")
