import logging
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.core.mail import EmailMessage, send_mail
from django.shortcuts import get_object_or_404
from django.utils.encoding import force_bytes
from django.utils.html import strip_tags
from django.utils.http import urlsafe_base64_encode
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.decorators import api_view, permission_classes, throttle_classes
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle
from main.google_auth import verify_google_id_token
from main.models import Achievements, Education, Experience
from main.permissions import IsPortfolioOwnerOrEditorOrReadOnly
from main.serializers import (
    AchievementsSerializer,
    ContactMessageSerializer,
    EducationSerializer,
    ExperienceSerializer,
    GoogleLoginSerializer,
    PasswordResetConfirmSerializer,
    PasswordResetRequestSerializer,
    RegisterSerializer,
)

# ---------- helper bersama (pola sama untuk Achievements, Experience, dan Education) ----------
# Note: awalnya saya nulis view-nya satu-satu per model dan hasilnya hampir kembar semua.
# Biar ga copy-paste terus, saya pisahin jadi 3 helper (_list, _detail, _star) yang dipakai ulang.
# Validasi data ada di serializer dan izin akses ada di permission class,
# jadi di sini cuma ngurus alur request -> response + status code-nya.

def _list(request, model, serializer_class, search_field="title", order_fields=None):
    """GET/HEAD -> daftar data (bisa dicari lewat ?<search_field>=...), POST -> buat data baru."""
    if request.method in ("GET", "HEAD"):
        if order_fields is None:
            order_fields = ("title", "id")
        # prefetch_related supaya hitung star ga bikin query baru untuk tiap baris (N+1)
        items = model.objects.prefetch_related("starred_by").order_by(*order_fields)
        search_value = request.query_params.get(search_field, "").strip()
        if search_value:
            items = items.filter(**{f"{search_field}__icontains": search_value})
        serializer = serializer_class(items, many=True, context={"request": request})
        return Response(serializer.data)

    # POST: kalau data tidak valid, raise_exception otomatis balikin 400 beserta pesan errornya
    serializer = serializer_class(data=request.data, context={"request": request})
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response(serializer.data, status=status.HTTP_201_CREATED)


def _detail(request, model, serializer_class, pk):
    """GET/HEAD -> satu data, PUT/PATCH -> ubah data, DELETE -> hapus data."""
    # kalau id-nya ga ada langsung 404
    obj = get_object_or_404(model.objects.prefetch_related("starred_by"), pk=pk)

    if request.method in ("GET", "HEAD"):
        return Response(serializer_class(obj, context={"request": request}).data)

    if request.method == "DELETE":
        obj.delete()
        # 204 = berhasil tapi memang tidak ada isi yang dikembalikan
        return Response(status=status.HTTP_204_NO_CONTENT)

    # PUT = semua field wajib dikirim, PATCH = partial=True jadi boleh kirim sebagian saja
    serializer = serializer_class(
        obj, data=request.data, partial=request.method == "PATCH",
        context={"request": request},
    )
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response(serializer.data)


def _star(request, model, serializer_class, pk):
    """Toggle star: kalau user sudah nge-star berarti di-unstar, kalau belum berarti di-star."""
    obj = get_object_or_404(model, pk=pk)
    # yang dipakai selalu request.user (bukan dari body), jadi user ga bisa nge-star atas nama orang lain
    if obj.starred_by.filter(pk=request.user.pk).exists():
        obj.starred_by.remove(request.user)
    else:
        obj.starred_by.add(request.user)
    return Response(serializer_class(obj, context={"request": request}).data)


# Tiap endpoint di bawah ini dibuat dengan pola yang sama:
# - autentikasi            -> pakai DEFAULT_AUTHENTICATION_CLASSES di settings.py (Token untuk mobile, Session untuk web)
# - permission_classes    -> yang nentuin siapa boleh ngapain (lihat main/permissions.py)
# - IsAuthenticated       -> khusus endpoint star, siapa pun yang sudah login boleh

# ---------- Achievements ----------

@api_view(["GET", "HEAD", "POST"])
@permission_classes([IsPortfolioOwnerOrEditorOrReadOnly])
def achievements_list(request):
    return _list(request, Achievements, AchievementsSerializer)


@api_view(["GET", "HEAD", "PUT", "PATCH", "DELETE"])
@permission_classes([IsPortfolioOwnerOrEditorOrReadOnly])
def achievements_detail(request, achievements_id):
    return _detail(request, Achievements, AchievementsSerializer, achievements_id)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def achievements_star(request, achievements_id):
    return _star(request, Achievements, AchievementsSerializer, achievements_id)


# ---------- Experience ----------

@api_view(["GET", "HEAD", "POST"])
@permission_classes([IsPortfolioOwnerOrEditorOrReadOnly])
def experience_list(request):
    return _list(request, Experience, ExperienceSerializer)


@api_view(["GET", "HEAD", "PUT", "PATCH", "DELETE"])
@permission_classes([IsPortfolioOwnerOrEditorOrReadOnly])
def experience_detail(request, experience_id):
    return _detail(request, Experience, ExperienceSerializer, experience_id)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def experience_star(request, experience_id):
    return _star(request, Experience, ExperienceSerializer, experience_id)


# ---------- Education ----------

@api_view(["GET", "HEAD", "POST"])
@permission_classes([IsPortfolioOwnerOrEditorOrReadOnly])
def education_list(request):
    return _list(
        request,
        Education,
        EducationSerializer,
        search_field="institution",
        order_fields=("institution", "id"),
    )


@api_view(["GET", "HEAD", "PUT", "PATCH", "DELETE"])
@permission_classes([IsPortfolioOwnerOrEditorOrReadOnly])
def education_detail(request, education_id):
    return _detail(request, Education, EducationSerializer, education_id)


@api_view(["POST"])
@permission_classes([IsAuthenticated])
def education_star(request, education_id):
    return _star(request, Education, EducationSerializer, education_id)


# ---------- Logout token (Tutorial 10) ----------

@api_view(["POST"])
@permission_classes([IsAuthenticated])
def api_logout(request):
    """Cabut token milik pemanggil. Kalau login lewat session, request.auth = None."""
    if request.auth is not None:
        request.auth.delete()
    return Response(status=status.HTTP_204_NO_CONTENT)


# ---------- Registrasi akun (untuk aplikasi Flutter) ----------

@api_view(["POST"])
@permission_classes([AllowAny])
def api_register(request):
    """
    Buat akun baru. Terbuka untuk siapa saja (AllowAny), jadi tidak butuh token.
    Data tidak valid (email/username sudah dipakai, password lemah, dll.) -> 400
    beserta pesan errornya. Akun yang dibuat adalah user biasa (bukan superuser).
    """
    serializer = RegisterSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response({"detail": "Akun berhasil dibuat."}, status=status.HTTP_201_CREATED)


# ---------- Lupa kata sandi ----------

User = get_user_model()
logger = logging.getLogger(__name__)


class PasswordResetThrottle(AnonRateThrottle):
    scope = "password_reset"


class PasswordResetConfirmThrottle(AnonRateThrottle):
    """Batas sendiri untuk konfirmasi, supaya salah ketik kode tidak menghabiskan jatah kirim email."""

    scope = "password_reset_confirm"


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([PasswordResetThrottle])
def api_password_reset(request):
    """
    Kirim kode atur ulang ke email. Respons SELALU sama (200) baik email terdaftar
    maupun tidak, supaya endpoint ini tidak bisa dipakai menebak email yang terdaftar.
    Kode berbentuk "<uid>.<token>" dan dimasukkan di layar Atur Ulang Kata Sandi.
    """
    serializer = PasswordResetRequestSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    email = serializer.validated_data["email"]

    if settings.EMAIL_BACKEND.endswith("console.EmailBackend"):
        # Kode hanya dicetak di log server, tidak sampai ke inbox pengguna.
        logger.warning(
            "EMAIL_BACKEND masih console: email reset password TIDAK dikirim sungguhan. "
            "Set EMAIL_BACKEND, EMAIL_HOST_USER, dan EMAIL_HOST_PASSWORD di environment server."
        )

    for user in User.objects.filter(email__iexact=email, is_active=True):
        uid = urlsafe_base64_encode(force_bytes(user.pk))
        code = f"{uid}.{default_token_generator.make_token(user)}"
        try:
            send_mail(
                subject="Kode atur ulang kata sandi MyPortfolio",
                message=(
                    f"Halo {user.first_name or user.username},\n\n"
                    "Kami menerima permintaan untuk mengatur ulang kata sandi akunmu.\n"
                    "Salin kode berikut ke aplikasi (berlaku 1 jam):\n\n"
                    f"{code}\n\n"
                    "Jika bukan kamu yang meminta, abaikan email ini."
                ),
                from_email=None,  # pakai DEFAULT_FROM_EMAIL
                recipient_list=[user.email],
            )
        except Exception:
            # Gagal kirim email dicatat di log, tapi tidak dibocorkan ke klien.
            logger.exception("Gagal mengirim email reset password")

    return Response(
        {"detail": "Jika email terdaftar, kode atur ulang sudah dikirim."},
        status=status.HTTP_200_OK,
    )


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([PasswordResetConfirmThrottle])
def api_password_reset_confirm(request):
    """Ganti kata sandi memakai uid + token dari kode di email."""
    serializer = PasswordResetConfirmSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    serializer.save()
    return Response({"detail": "Kata sandi diperbarui."}, status=status.HTTP_200_OK)


# ---------- Login dengan Google ----------

class GoogleLoginThrottle(AnonRateThrottle):
    scope = "google_login"


def _unique_username(base):
    """Username unik dari bagian depan email, mis. alisa@gmail.com -> alisa, alisa1, ..."""
    base = re.sub(r"[^\w.@+-]", "", base)[:140] or "user"
    candidate, n = base, 0
    while User.objects.filter(username__iexact=candidate).exists():
        n += 1
        candidate = f"{base}{n}"
    return candidate


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([GoogleLoginThrottle])
def api_google_login(request):
    """
    Tukar ID token Google (dari aplikasi Flutter) menjadi token DRF.
    Token diverifikasi ke Google; akun dicocokkan lewat email yang sudah
    terverifikasi, dan dibuat otomatis jika belum ada.
    """
    serializer = GoogleLoginSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)

    if not settings.GOOGLE_CLIENT_IDS:
        return Response(
            {"detail": "Login Google belum dikonfigurasi di server."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    try:
        info = verify_google_id_token(
            serializer.validated_data["id_token"], settings.GOOGLE_CLIENT_IDS
        )
    except ValueError:
        return Response(
            {"detail": "Token Google tidak valid."}, status=status.HTTP_400_BAD_REQUEST
        )

    email = info["email"].lower()
    user = User.objects.filter(email__iexact=email).first()
    if user is None:
        user = User(
            username=_unique_username(email.split("@")[0]),
            email=email,
            first_name=(info.get("given_name") or "")[:150],
            last_name=(info.get("family_name") or "")[:150],
        )
        user.set_unusable_password()  # masuk hanya lewat Google, sampai ia atur sandi
        user.save()
    elif not user.is_active:
        return Response(
            {"detail": "Akun dinonaktifkan."}, status=status.HTTP_403_FORBIDDEN
        )

    token, _ = Token.objects.get_or_create(user=user)
    return Response({"token": token.key}, status=status.HTTP_200_OK)


# ---------- Akun & Profil (untuk aplikasi Flutter) ----------

def _profile_payload(user):
    return {
        "username": user.username,
        "email": user.email,
        "full_name": user.get_full_name().strip(),
    }


@api_view(["GET", "PATCH"])
@permission_classes([IsAuthenticated])
def api_me(request):
    """
    GET   -> data akun milik pemanggil (username, email, full_name).
    PATCH -> ubah full_name saja; username dan email tidak bisa diubah di sini.
    """
    user = request.user
    if request.method == "PATCH":
        full_name = strip_tags(str(request.data.get("full_name", ""))).strip()
        if not full_name:
            return Response(
                {"full_name": ["Nama lengkap tidak boleh kosong."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        first, _, last = full_name.partition(" ")
        user.first_name = first[:150]
        user.last_name = last.strip()[:150]
        user.save(update_fields=["first_name", "last_name"])
    return Response(_profile_payload(user))


# ---------- Contact Me ----------
# Form "Send Me a Message" di aplikasi Flutter. Tidak butuh login, jadi dibatasi
# per IP (rate "contact" di settings) supaya tidak dipakai untuk spam.

class ContactThrottle(AnonRateThrottle):
    scope = "contact"


@api_view(["POST"])
@permission_classes([AllowAny])
@throttle_classes([ContactThrottle])
def api_contact(request):
    """
    Terima pesan pengunjung lalu teruskan ke email pemilik portofolio
    (settings.CONTACT_RECIPIENT_EMAIL). Email pengirim dipasang sebagai Reply-To,
    jadi pemilik bisa langsung membalas lewat Gmail.

    201 -> terkirim | 400 -> data tidak valid | 429 -> terlalu sering
    503 -> penerima belum dikonfigurasi | 502 -> server email gagal mengirim
    """
    serializer = ContactMessageSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    data = serializer.validated_data

    recipient = settings.CONTACT_RECIPIENT_EMAIL
    if not recipient:
        logger.error("CONTACT_RECIPIENT_EMAIL belum diisi; pesan kontak tidak bisa dikirim")
        return Response(
            {"detail": "Penerima email belum dikonfigurasi di server."},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    # Subjek satu baris saja: baris baru pada nama bisa dipakai untuk menyisipkan header.
    name = " ".join(data["name"].split())
    email = EmailMessage(
        subject=f"[MyPortfolio] Pesan baru dari {name}",
        body=(
            f"Nama  : {name}\n"
            f"Email : {data['email']}\n\n"
            "Pesan:\n"
            f"{data['message']}\n"
        ),
        from_email=None,  # pakai DEFAULT_FROM_EMAIL
        to=[recipient],
        reply_to=[data["email"]],
    )
    try:
        email.send(fail_silently=False)
    except Exception:
        logger.exception("Gagal mengirim email pesan kontak")
        return Response(
            {"detail": "Server belum bisa mengirim email. Coba lagi nanti."},
            status=status.HTTP_502_BAD_GATEWAY,
        )

    return Response({"detail": "Pesan terkirim."}, status=status.HTTP_201_CREATED)
