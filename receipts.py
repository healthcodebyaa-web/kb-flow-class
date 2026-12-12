"""Bounded validation for a single, non-animated PNG screenshot.

Inspect chunks and inflate in 64 KiB pieces. Never allocate an image-sized bitmap.
"""
import math
import struct
import zlib
from pathlib import Path

from server_errors import RegistrationError

MAX_FILE_BYTES = 3 * 1024 * 1024
MAX_DIMENSION = 6000
MAX_PIXELS = 16_000_000
SIGNATURE = b'\x89PNG\r\n\x1a\n'


def invalid(message='Adjunta un pantallazo PNG válido, sin animación.'):
    return RegistrationError(message, fields={'receipt': message})


def validate_png(filename, content, max_file_bytes=MAX_FILE_BYTES):
    if not content:
        raise invalid('Adjunta un pantallazo PNG del comprobante.')
    if len(content) > max_file_bytes:
        raise RegistrationError('El pantallazo supera los 3 MB. Recorta la imagen o guarda un PNG más pequeño.',
                                status=413, fields={'receipt': 'El PNG debe pesar como máximo 3 MB.'})
    original = Path(str(filename).replace('\\', '/')).name
    original = ''.join(character for character in original if character.isprintable())[:120]
    if Path(original).suffix.lower() != '.png' or not content.startswith(SIGNATURE):
        raise invalid('Solo se admite un archivo PNG. Cambiar la extensión no convierte una imagen a PNG.')
    offset = 8
    compressed = []
    width = height = depth = color = interlace = None
    ended = seen_data = ended_data = False
    seen_palette = False
    while offset < len(content):
        if offset + 12 > len(content):
            raise invalid()
        length, = struct.unpack_from('>I', content, offset)
        end = offset + 12 + length
        if end > len(content):
            raise invalid()
        kind = content[offset + 4:offset + 8]
        if not kind.isalpha() or kind[2] & 32:
            raise invalid()
        chunk = content[offset + 8:offset + 8 + length]
        crc, = struct.unpack_from('>I', content, offset + 8 + length)
        if zlib.crc32(kind + chunk) & 0xffffffff != crc:
            raise invalid('El PNG está dañado. Adjunta nuevamente el pantallazo original.')
        if width is None:
            if kind != b'IHDR' or length != 13:
                raise invalid()
            width, height, depth, color, compression, filtering, interlace = struct.unpack('>IIBBBBB', chunk)
            valid_depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
            if (not width or not height or max(width, height) > MAX_DIMENSION or width * height > MAX_PIXELS):
                raise invalid('El PNG es demasiado grande: máximo 6000 píxeles por lado y 16 megapíxeles.')
            if depth not in valid_depths.get(color, ()) or compression != 0 or filtering != 0 or interlace not in (0, 1):
                raise invalid()
        elif kind in (b'IHDR', b'acTL', b'fcTL', b'fdAT'):
            raise invalid()
        elif kind == b'PLTE':
            if seen_data or seen_palette or color in (0, 4) or not length or length > 768 or length % 3:
                raise invalid()
            if color == 3 and length // 3 > 2 ** depth:
                raise invalid()
            seen_palette = True
        elif kind == b'IDAT':
            if ended_data or (color == 3 and not seen_palette):
                raise invalid()
            seen_data = True
            compressed.append(chunk)
        elif kind == b'IEND':
            if length or not seen_data or end != len(content):
                raise invalid()
            ended = True
            break
        else:
            if not kind[0] & 32:
                raise invalid()
            if seen_data:
                ended_data = True
        offset = end
    if not ended:
        raise invalid()
    samples = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[color]
    passes = [(0, 0, 1, 1)] if not interlace else [
        (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
        (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2)]
    expected = 0
    row_passes = []
    for x, y, dx, dy in passes:
        columns, rows = max(0, math.ceil((width - x) / dx)), max(0, math.ceil((height - y) / dy))
        if columns and rows:
            stride = 1 + math.ceil(columns * samples * depth / 8)
            row_passes.append((stride, rows))
            expected += rows * stride
    inflater = zlib.decompressobj()
    actual = 0
    next_filter = pass_index = 0
    stride, rows_left = row_passes[0]
    try:
        for chunk in compressed:
            pending = chunk
            while pending:
                output = inflater.decompress(pending, 65536)
                start = actual
                actual += len(output)
                if actual > expected:
                    raise invalid()
                while next_filter < actual:
                    if output[next_filter - start] > 4:
                        raise invalid()
                    next_filter += stride
                    rows_left -= 1
                    if not rows_left:
                        pass_index += 1
                        if pass_index < len(row_passes):
                            stride, rows_left = row_passes[pass_index]
                pending = inflater.unconsumed_tail
            if inflater.unused_data:
                raise invalid()
        if not inflater.eof or actual != expected:
            raise invalid()
    except zlib.error:
        raise invalid('El PNG no se pudo leer. Adjunta nuevamente el pantallazo original.') from None
    return original, '.png', 'image/png'
