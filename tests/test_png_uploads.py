import struct
import tracemalloc
import zlib

import test_registrations as base
from receipts import MAX_FILE_BYTES, validate_png
from server import RegistrationError, parse_multipart


def chunk(kind, content):
    return struct.pack('>I', len(content)) + kind + content + struct.pack('>I', zlib.crc32(kind + content) & 0xffffffff)


def png(width=1, height=1, raw=b'\0\0\x99\x88\xff', before=b''):
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)) + before + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')


class ScreenshotTests(base.StoreTestCase):
    def rejected(self, filename, content):
        with self.assertRaises(RegistrationError):
            self.store.register(base.fields(), filename, content)
        self.assertEqual(self.count(), 0)
        self.assertEqual(list(self.store.receipts_dir.iterdir()), [])

    def test_one_valid_png_is_accepted(self):
        self.assertEqual(validate_png('../pantallazo.PNG', base.PNG), ('pantallazo.PNG', '.png', 'image/png'))

    def test_jpeg_pdf_webp_or_fake_png_are_rejected(self):
        for filename, content in [('pago.jpg', base.PNG), ('pago.pdf', b'%PDF-1.4\n%%EOF'), ('pago.png', b'%PDF-1.4\n%%EOF'), ('pago.webp', b'RIFF0000WEBP'), ('pago.png', b'not an image')]:
            with self.subTest(filename=filename): self.rejected(filename, content)

    def test_limit_is_exactly_three_megabytes(self):
        self.assertEqual(MAX_FILE_BYTES, 3 * 1024 * 1024)
        self.rejected('pago.png', b'\0' * (MAX_FILE_BYTES + 1))
        extra = b'Comment\0' + b'x' * (MAX_FILE_BYTES - len(png()) - 12 - len(b'Comment\0'))
        valid = png(before=chunk(b'tEXt', extra))
        self.assertEqual(len(valid), MAX_FILE_BYTES)
        self.assertEqual(validate_png('pago.png', valid)[2], 'image/png')

    def test_corrupted_crc_or_truncated_file_is_rejected(self):
        for content in [base.PNG[:-1], base.PNG[:35], base.PNG + b'extra', base.PNG[:45] + b'broken' + base.PNG[51:]]:
            self.rejected('pago.png', content)

    def test_excessive_dimensions_are_rejected_before_inflation(self):
        for width, height in [(0, 1), (1, 0), (6001, 1), (5000, 5000), (2**31, 2**31)]:
            self.rejected('pago.png', png(width, height))

    def test_compressed_bomb_does_not_allocate_large_bitmap(self):
        bomb = png(raw=b'\0' * (1024 * 1024))
        tracemalloc.start()
        try:
            self.rejected('pago.png', bomb)
            peak = tracemalloc.get_traced_memory()[1]
        finally: tracemalloc.stop()
        self.assertLess(peak, 2 * 1024 * 1024)

    def test_large_valid_image_is_validated_in_small_chunks(self):
        compressor = zlib.compressobj()
        compressed = b''.join(compressor.compress(b'\0' * 16001) for _ in range(4000)) + compressor.flush()
        content = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 4000, 4000, 8, 6, 0, 0, 0)) + chunk(b'IDAT', compressed) + chunk(b'IEND', b'')
        tracemalloc.start()
        try:
            self.assertEqual(validate_png('pago.png', content)[2], 'image/png')
            peak = tracemalloc.get_traced_memory()[1]
        finally: tracemalloc.stop()
        self.assertLess(peak, 2 * 1024 * 1024)

    def test_animation_is_rejected(self):
        self.rejected('pago.png', png(before=chunk(b'acTL', struct.pack('>II', 1, 0))))

    def test_two_files_are_rejected_by_multipart_parser(self):
        body, content_type = base.multipart(base.fields())
        closing = b'--HealthCodeTestBoundary--\r\n'
        extra = b'--HealthCodeTestBoundary\r\nContent-Disposition: form-data; name="receipt"; filename="otro.png"\r\nContent-Type: image/png\r\n\r\n' + base.PNG + b'\r\n'
        with self.assertRaises(RegistrationError): parse_multipart(content_type, body.replace(closing, extra + closing))

    def test_extra_file_in_another_field_is_rejected(self):
        body, content_type = base.multipart(base.fields())
        closing = b'--HealthCodeTestBoundary--\r\n'
        extra = b'--HealthCodeTestBoundary\r\nContent-Disposition: form-data; name="extra"; filename="otro.png"\r\n\r\n' + base.PNG + b'\r\n'
        with self.assertRaises(RegistrationError): parse_multipart(content_type, body.replace(closing, extra + closing))

    def test_invalid_scanline_filter_and_missing_palette_are_rejected(self):
        self.rejected('pago.png', png(raw=b'\x05\0\0\0\xff'))
        indexed = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 3, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(b'\0\0')) + chunk(b'IEND', b'')
        self.rejected('pago.png', indexed)
