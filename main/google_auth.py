from google.auth.transport import requests as google_requests
from google.oauth2 import id_token


def verify_google_id_token(token, allowed_audiences):
    """
    Verifikasi ID token Google dan kembalikan isinya (email, nama, dll.).

    verify_oauth2_token memeriksa tanda tangan Google, masa berlaku, dan penerbit.
    Audience diperiksa manual di sini supaya bisa menerima beberapa Client ID.
    Melempar ValueError jika token tidak valid.
    """
    info = id_token.verify_oauth2_token(token, google_requests.Request())
    if info.get("aud") not in allowed_audiences:
        raise ValueError("Token Google bukan untuk aplikasi ini.")
    if not info.get("email") or not info.get("email_verified"):
        raise ValueError("Email Google belum terverifikasi.")
    return info
