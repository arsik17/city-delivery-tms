from io import BytesIO

from PIL import ExifTags, Image, UnidentifiedImageError

MAX_BYTES = 5 * 1024 * 1024
MAX_PIXELS = 50_000_000
MAX_SIDE = 1600
FORMATS = ["JPEG", "PNG", "WEBP"]
# how to turn the picture upright, by the orientation the phone has written
TURNS = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}


class PhotoError(Exception):
    """The file is refused, the text is shown to the user."""


def clean_photo(file):
    """Draws the picture anew: no hidden data of the phone, nothing but pixels, a small size."""
    if file.size > MAX_BYTES:
        raise PhotoError("Фото больше 5 МБ, сделайте снимок поменьше")
    try:
        with Image.open(file, formats=FORMATS) as image:
            # the size is known before the pixels are unpacked into memory
            if image.width * image.height > MAX_PIXELS:
                raise PhotoError("Слишком большой снимок, сделайте другой")
            # ImageOps.exif_transpose also rewrites the other tags and fails on damaged ones
            turn = TURNS.get(image.getexif().get(ExifTags.Base.Orientation))
            picture = image.convert("RGB")
    except (
        UnidentifiedImageError,
        Image.DecompressionBombError,
        OSError,
        SyntaxError,
        ValueError,
    ) as error:
        raise PhotoError("Файл не похож на фото, сделайте снимок еще раз") from error
    if turn is not None:
        picture = picture.transpose(turn)
    picture.thumbnail((MAX_SIDE, MAX_SIDE))
    # a new picture carries over the pixels only
    clean = Image.new("RGB", picture.size)
    clean.paste(picture)
    result = BytesIO()
    clean.save(result, "JPEG", quality=80)
    return result.getvalue()
