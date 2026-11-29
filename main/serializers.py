import os
import secrets

from django.contrib.auth import get_user_model
from django.contrib.auth.tokens import default_token_generator
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils.encoding import force_str
from django.utils.html import strip_tags
from django.utils.http import urlsafe_base64_decode
from rest_framework import serializers

from main.models import Achievements, Education, Experience


def _is_safe_url(value, allow_relative=False):
    """URL kosong, http(s), atau (opsional) path relatif seperti /static/img/a.png."""
    # Note: ini buat nolak skema berbahaya kayak javascript:alert(1) di field logo/website/gambar.
    # "//" dilarang juga karena itu bisa dianggap browser sebagai URL ke domain lain.
    if not value:
        return True
    if value.startswith(("http://", "https://")):
        return True
    return allow_relative and value.startswith("/") and not value.startswith("//")


class StarFieldsMixin(serializers.Serializer):
    """
    Field hasil perhitungan untuk model yang punya relasi starred_by.
    Ketiganya SerializerMethodField, jadi otomatis read-only: kalau client nekat kirim
    star_count=99 lewat POST/PUT, nilainya diabaikan dan tetap dihitung dari database.
    Dibuat sebagai mixin biar ga ditulis ulang di tiga serializer.
    """

    star_count = serializers.SerializerMethodField()
    is_starred = serializers.SerializerMethodField()
    starred_by_names = serializers.SerializerMethodField()

    def get_star_count(self, obj):
        return obj.starred_by.count()

    def get_is_starred(self, obj):
        # request diambil dari context yang dikirim view; user yang belum login selalu False
        request = self.context.get("request")
        if request is None or not request.user.is_authenticated:
            return False
        return request.user in obj.starred_by.all()

    def get_starred_by_names(self, obj):
        # cuma username yang dikeluarkan, jadi data sensitif user (email, password) tidak ikut bocor
        return ", ".join(user.username for user in obj.starred_by.all())


class AchievementsSerializer(StarFieldsMixin, serializers.ModelSerializer):
    # Sama seperti AchievementsForm: membuat data baru wajib menyertakan kode rahasia.
    secret_code = serializers.CharField(write_only=True, required=False)

    class Meta:
        model = Achievements
        fields = [
            "id", "title", "period", "description", "category",
            "achievements_image_url",
            "star_count", "is_starred", "starred_by_names",
            "secret_code",
        ]
        read_only_fields = ["id"]

    # validate_<nama_field> dipanggil otomatis oleh DRF untuk tiap field.
    # strip_tags dipakai biar input kayak "<script>..." ga tersimpan ke database (cegah XSS).
    def validate_title(self, value):
        value = strip_tags(value).strip()
        if not value:
            raise serializers.ValidationError("Nama penghargaan tidak boleh hanya berisi tag HTML.")
        return value

    def validate_period(self, value):
        return strip_tags(value or "").strip()

    def validate_description(self, value):
        value = strip_tags(value).strip()
        if not value:
            raise serializers.ValidationError("Deskripsi penghargaan tidak boleh kosong.")
        return value

    # validate() dipakai untuk aturan yang melibatkan lebih dari satu field / konteks request
    def validate(self, attrs):
        # secret_code bukan kolom model, jadi selalu dibuang dari data yang disimpan.
        code = attrs.pop("secret_code", None)

        # Kode rahasia hanya diwajibkan saat membuat achievement baru (POST).
        # Update (PUT/PATCH) tidak perlu memasukkan ulang kode, sama seperti form edit
        # di halaman Achievements yang menyembunyikan field-nya.
        if self.instance is not None:
            return attrs

        # Di API, menulis data hanya boleh superuser (lihat IsSuperuserOrReadOnly), dan
        # superuser sudah terautentikasi lewat token, jadi tidak perlu kode rahasia lagi.
        # Tanpa pengecualian ini aplikasi Flutter selalu gagal (400) saat menambah
        # sertifikasi karena form mobile tidak punya kolom kode rahasia.
        request = self.context.get("request")
        if request is not None and request.user.is_superuser:
            return attrs

        # compare_digest dipakai (bukan ==) supaya perbandingan kodenya aman dari timing attack
        expected = os.getenv("PORTOFOLIO_SECRET")
        if not code or not expected or not secrets.compare_digest(code, expected):
            raise serializers.ValidationError({
                "secret_code": ["Kode rahasia yang anda masukkan salah."]
            })

        return attrs


class ExperienceSerializer(StarFieldsMixin, serializers.ModelSerializer):
    # label kategori yang enak dibaca (mis. "Part-Time"); read_only karena cuma buat tampilan
    category_display = serializers.CharField(source="get_category_display", read_only=True)

    class Meta:
        model = Experience
        fields = [
            "id", "title", "institution", "period", "category", "category_display",
            "description", "logo", "website",
            "star_count", "is_starred", "starred_by_names",
        ]
        read_only_fields = ["id"]

    def validate_title(self, value):
        value = strip_tags(value).strip()
        if not value:
            raise serializers.ValidationError("Nama experience tidak boleh kosong.")
        return value

    def validate_institution(self, value):
        return strip_tags(value or "").strip()

    def validate_period(self, value):
        return strip_tags(value or "").strip()

    def validate_description(self, value):
        value = strip_tags(value).strip()
        if not value:
            raise serializers.ValidationError("Deskripsi experience tidak boleh kosong.")
        return value

    def validate_logo(self, value):
        value = strip_tags(value or "").strip()
        if not _is_safe_url(value, allow_relative=True):
            raise serializers.ValidationError("Logo harus berupa path /static/... atau URL http(s).")
        return value

    def validate_website(self, value):
        value = strip_tags(value or "").strip()
        if not _is_safe_url(value):
            raise serializers.ValidationError("Website harus berupa URL http(s).")
        return value

class EducationSerializer(StarFieldsMixin, serializers.ModelSerializer):
    # Education tidak butuh secret_code seperti Achievements, jadi validasinya cuma
    # bersihin tag HTML dan memastikan field wajib tidak kosong.
    class Meta:
        model = Education
        fields = [
            "id",
            "institution",
            "degree",
            "period",
            "logo",
            "website",
            "star_count",
            "is_starred",
            "starred_by_names",
        ]
        # field hasil perhitungan ditulis eksplisit di sini juga biar jelas kalau ini tidak bisa diisi client
        read_only_fields = [
            "id",
            "star_count",
            "is_starred",
            "starred_by_names",
        ]

    def validate_institution(self, value):
        value = strip_tags(value or "").strip()
        if not value:
            raise serializers.ValidationError("Nama institusi pendidikan tidak boleh kosong.")
        return value

    def validate_degree(self, value):
        value = strip_tags(value or "").strip()
        if not value:
            raise serializers.ValidationError("Gelar atau jurusan pendidikan tidak boleh kosong.")
        return value

    def validate_period(self, value):
        return strip_tags(value or "").strip()

    def validate_logo(self, value):
        value = strip_tags(value or "").strip()
        if not _is_safe_url(value, allow_relative=True):
            raise serializers.ValidationError("Logo harus berupa path /static/... atau URL http(s).")
        return value

    def validate_website(self, value):
        value = strip_tags(value or "").strip()
        if not _is_safe_url(value):
            raise serializers.ValidationError("Website harus berupa URL http(s).")
        return value


# ---------- Registrasi akun (dipakai aplikasi Flutter) ----------

User = get_user_model()


class RegisterSerializer(serializers.Serializer):
    """
    Body JSON dari aplikasi Flutter: full_name, email, username, password.
    Bukan ModelSerializer karena full_name harus dipecah jadi first_name/last_name
    dan password harus di-hash lewat create_user (bukan disimpan apa adanya).
    password write_only, jadi tidak pernah ikut ke response.
    """

    full_name = serializers.CharField(max_length=150)
    email = serializers.EmailField()
    username = serializers.RegexField(
        r"^[\w.@+-]+$",
        max_length=150,
        error_messages={"invalid": "Username hanya boleh huruf, angka, dan . @ + - _"},
    )
    password = serializers.CharField(write_only=True, min_length=8, max_length=128)

    def validate_full_name(self, value):
        # strip_tags: sama seperti serializer lain, cegah tag HTML/XSS tersimpan
        value = strip_tags(value).strip()
        if not value:
            raise serializers.ValidationError("Nama lengkap tidak boleh kosong.")
        return value

    def validate_email(self, value):
        if User.objects.filter(email__iexact=value).exists():
            raise serializers.ValidationError("Email sudah dipakai.")
        return value.lower()

    def validate_username(self, value):
        # iexact: "Alisa" dan "alisa" dianggap username yang sama
        if User.objects.filter(username__iexact=value).exists():
            raise serializers.ValidationError("Username sudah dipakai.")
        return value

    def validate(self, attrs):
        # Validator password bawaan Django (terlalu umum, angka semua, mirip username, dll.).
        # Dijalankan di sini karena butuh username/email untuk cek "terlalu mirip".
        candidate = User(username=attrs["username"], email=attrs["email"])
        try:
            validate_password(attrs["password"], user=candidate)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"password": list(exc.messages)})
        return attrs

    def create(self, validated_data):
        first_name, _, last_name = validated_data["full_name"].partition(" ")
        return User.objects.create_user(
            username=validated_data["username"],
            email=validated_data["email"],
            password=validated_data["password"],
            first_name=first_name[:150],
            last_name=last_name.strip()[:150],
        )


# ---------- Lupa kata sandi (kode lewat email) ----------

class PasswordResetRequestSerializer(serializers.Serializer):
    email = serializers.EmailField()


class PasswordResetConfirmSerializer(serializers.Serializer):
    """
    uid + token berasal dari kode di email. Kalau uid/token salah atau kedaluwarsa,
    pesannya sengaja dibuat sama supaya penyerang tidak bisa membedakan penyebabnya.
    """

    uid = serializers.CharField()
    token = serializers.CharField()
    new_password = serializers.CharField(write_only=True, min_length=8, max_length=128)

    def validate(self, attrs):
        invalid = serializers.ValidationError(
            {"detail": "Kode tidak valid atau sudah kedaluwarsa."}
        )
        try:
            user = User.objects.get(pk=force_str(urlsafe_base64_decode(attrs["uid"])))
        except (TypeError, ValueError, OverflowError, User.DoesNotExist):
            raise invalid
        if not user.is_active or not default_token_generator.check_token(
            user, attrs["token"]
        ):
            raise invalid

        try:
            validate_password(attrs["new_password"], user=user)
        except DjangoValidationError as exc:
            raise serializers.ValidationError({"new_password": list(exc.messages)})

        attrs["user"] = user
        return attrs

    def save(self):
        user = self.validated_data["user"]
        user.set_password(self.validated_data["new_password"])
        user.save(update_fields=["password"])  # token lama otomatis tidak berlaku lagi
        return user


# ---------- Login dengan Google ----------

class GoogleLoginSerializer(serializers.Serializer):
    id_token = serializers.CharField(max_length=4096)


# ---------- Form Contact Me (diteruskan ke email pemilik) ----------

class ContactMessageSerializer(serializers.Serializer):
    """Batas panjang sama dengan form di aplikasi Flutter (nama 100, pesan 500)."""

    name = serializers.CharField(max_length=100)
    email = serializers.EmailField(max_length=254)
    message = serializers.CharField(max_length=500)
