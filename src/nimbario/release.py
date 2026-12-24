import filecmp
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

from . import jobs
from . import storage as s


def entries(root):
    def unreadable(error):
        raise error

    found = {}
    for base, folders, files in os.walk(root, onerror=unreadable):
        for name in folders + files:
            entry = Path(base) / name
            found[entry.relative_to(root)] = entry
    return found


def identical(first, second):
    filecmp.clear_cache()
    left, right = entries(first), entries(second)
    if left.keys() != right.keys():
        return False
    for name, source in left.items():
        target = right[name]
        source_mode = source.lstat().st_mode
        target_mode = target.lstat().st_mode
        if stat.S_IFMT(source_mode) != stat.S_IFMT(target_mode):
            return False
        if stat.S_ISLNK(source_mode):
            if source.readlink() != target.readlink():
                return False
        elif stat.S_ISREG(source_mode):
            if stat.S_IMODE(source_mode) != stat.S_IMODE(target_mode) or not filecmp.cmp(source, target, shallow=False):
                return False
        elif not stat.S_ISDIR(source_mode) or stat.S_IMODE(source_mode) != stat.S_IMODE(target_mode):
            return False
    return True


def release(profile, project, source, version=None, *, permanent=False):
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        raise s.Error("A liberação de espaço precisa de confirmação em um terminal interativo.")
    source = profile.local(source)
    if not source.is_dir() or source in profile.roots:
        raise s.Error("Escolha uma subpasta de projeto abaixo de uma raiz autorizada.")
    snapshot = s.select(profile, project, version)
    receipt = s.snapshot_summary(snapshot)
    if not receipt["full"]:
        raise s.Error("A liberação exige uma versão gerada com backup --full, sem as exclusões-padrão.")
    if not permanent and not shutil.which("gio"):
        raise s.Error("Instale o gio para usar a lixeira ou escolha --permanent no terminal.")
    with tempfile.TemporaryDirectory(prefix=".nimbario-verificacao-", dir=source.parent) as folder:
        verified = Path(folder) / "verified"
        check = subprocess.run(profile.restic("restore", snapshot["id"], "--target", str(verified), "--verify"),
                               stdout=sys.stderr)
        if check.returncode or not identical(source, verified):
            raise s.Error("A cópia restaurada difere da pasta local. Guarde uma versão completa atualizada.")
        action = "APAGAR" if permanent else "LIXEIRA"
        print(f"Versão {receipt['version']} conferida. Digite {action} para confirmar a ação sobre {source}.",
              file=sys.stderr)
        if input().strip() != action:
            return {"removed": False}
        if not identical(source, verified):
            raise s.Error("O projeto mudou desde a verificação. Nenhum arquivo foi removido.")
        if permanent:
            # Quarantine beside the original on the same filesystem, outside the temporary cleanup.
            held = Path(tempfile.mkdtemp(prefix=".nimbario-liberacao-", dir=source.parent))
            quarantined = held / source.name
            try:
                jobs.atomic_publish(source, quarantined)
                if not identical(quarantined, verified):
                    jobs.atomic_publish(quarantined, source)
                    raise s.Error("O projeto mudou durante a liberação. A pasta original foi restaurada.")
                shutil.rmtree(quarantined)
            except OSError as exc:
                raise s.Error(f"Não foi possível remover a cópia por completo. Confira {held}.") from exc
            finally:
                if not any(held.iterdir()):
                    held.rmdir()
        else:
            s.invoke(["gio", "trash", str(source)])
    return {"removed": True, "permanent": permanent, "version": receipt["version"]}
