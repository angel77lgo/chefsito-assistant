from ninja import Schema


class ImageUploadOut(Schema):
    object_name: str
    url: str
    content_type: str
    size: int
