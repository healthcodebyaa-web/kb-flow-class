"""Build an empty static output: all public requests go through the allowlisted handler."""
from pathlib import Path
import shutil

output = Path(__file__).resolve().parents[1] / 'dist'
if output.is_symlink():
    raise SystemExit('dist no puede ser un enlace simbólico.')
if output.exists():
    shutil.rmtree(output)
output.mkdir()
# Never copy the repository root or data/ into Vercel's public output.
(output / '.gitkeep').touch()
print('Vercel: función Python preparada; salida estática sin archivos privados.')
