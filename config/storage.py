"""Where uploaded car photos are stored."""


def media_storage(bucket, region):
    """Local disk by default; a private S3 bucket when MEDIA_BUCKET is set."""
    if not bucket:
        return {"BACKEND": "django.core.files.storage.FileSystemStorage"}
    return {
        "BACKEND": "storages.backends.s3.S3Storage",
        "OPTIONS": {
            "bucket_name": bucket,
            "region_name": region,
            "signature_version": "s3v4",
            "addressing_style": "virtual",  # puts the region in photo links
            "default_acl": None,
            "querystring_auth": True,  # private bucket: every link is signed
            "querystring_expire": 600,
            "file_overwrite": False,
        },
    }
