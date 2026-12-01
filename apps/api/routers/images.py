from ninja import File, Router, UploadedFile
from ninja.errors import HttpError
from apps.api.auth import JWTAuth
from apps.api.schemas.images import ImageUploadOut
from apps.pantry.services.image_service import (
    ImageTooLargeError,
    InvalidImageError,
    upload_user_image,
)

router = Router(tags=["images"])


@router.post("/upload/", auth=JWTAuth(), response={201: ImageUploadOut})
def upload_image_endpoint(request, file: UploadedFile = File(...)):
    try:
        result = upload_user_image(
            user=request.auth,
            data=file.read(),
            content_type=file.content_type,
        )
    except InvalidImageError as exc:
        raise HttpError(400, str(exc))
    except ImageTooLargeError as exc:
        raise HttpError(413, str(exc))

    return 201, result
