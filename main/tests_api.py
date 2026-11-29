import os
import uuid
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import override_settings

from django.contrib.auth.models import Group, User
from django.urls import reverse
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient, APITestCase
from main.models import Achievements, Education, Experience

SECRET = "test-secret"

class ResourceAPITestMixin:
    """
    Pola uji yang sama untuk Achievements dan Experience.
    Subclass wajib mengisi: basename, model, create_kwargs, payload,
    patch_payload, invalid_field_case.
    """

    secret = {}  # tambahan field wajib saat menulis (Achievements: secret_code)

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {"PORTOFOLIO_SECRET": SECRET})
        patcher.start()
        self.addCleanup(patcher.stop)

        self.owner = User.objects.create_superuser(
            username="owner", password="test-password", email="owner@example.com",
        )
        self.visitor = User.objects.create_user(username="visitor", password="test-password")
        self.obj = self.model.objects.create(**self.create_kwargs)

        self.list_url = reverse(f"api:{self.basename}-list")
        self.detail_url = reverse(f"api:{self.basename}-detail", args=[self.obj.id])
        self.star_url = reverse(f"api:{self.basename}-star", args=[self.obj.id])

    # ----- baca -----
    def test_public_list_and_detail(self):
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["id"], str(self.obj.id))
        self.assertFalse(response.data[0]["is_starred"])
        self.assertNotIn("fields", response.data[0])
        self.assertNotIn("secret_code", response.data[0])
        self.assertEqual(self.client.get(self.detail_url).status_code, status.HTTP_200_OK)

    def test_search_and_empty_results(self):
        response = self.client.get(self.list_url, {"title": self.create_kwargs["title"][:4].upper()})
        self.assertEqual(len(response.data), 1)
        response = self.client.get(self.list_url, {"title": "not-found"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, [])

    def test_missing_object(self):
        url = reverse(f"api:{self.basename}-detail", args=[uuid.uuid4()])
        self.assertEqual(self.client.get(url).status_code, status.HTTP_404_NOT_FOUND)

    # ----- izin -----
    def test_guest_and_visitor_cannot_write(self):
        # Sejak Tutorial 10, TokenAuthentication ada di urutan pertama sehingga:
        # - tamu (belum login)          -> 401 Unauthorized
        # - user login tanpa hak akses  -> 403 Forbidden
        for user, expected in (
            (None, status.HTTP_401_UNAUTHORIZED),
            (self.visitor, status.HTTP_403_FORBIDDEN),
        ):
            self.client.force_authenticate(user=user)
            self.assertEqual(self.client.post(self.list_url, self.payload, format="json").status_code, expected)
            self.assertEqual(self.client.patch(self.detail_url, self.patch_payload, format="json").status_code, expected)
            self.assertEqual(self.client.delete(self.detail_url).status_code, expected)
        self.assertEqual(self.model.objects.count(), 1)
        self.obj.refresh_from_db()
        self.assertEqual(self.obj.title, self.create_kwargs["title"])

    def test_staff_without_superuser_cannot_write(self):
        self.visitor.is_staff = True
        self.visitor.save()
        self.client.force_authenticate(user=self.visitor)
        response = self.client.patch(self.detail_url, self.patch_payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)

    def test_editor_group_cannot_write(self):
        # Group "Editor" (peran web Tugas 4) tidak punya hak tulis di API:
        # tambah, edit, dan hapus hanya untuk superuser.
        self.visitor.groups.add(Group.objects.create(name="Editor"))
        self.client.force_authenticate(user=self.visitor)

        self.assertEqual(self.client.post(self.list_url, self.payload, format="json").status_code, 403)
        self.assertEqual(self.client.patch(self.detail_url, self.patch_payload, format="json").status_code, 403)
        self.assertEqual(self.client.put(self.detail_url, self.payload, format="json").status_code, 403)
        self.assertEqual(self.client.delete(self.detail_url).status_code, 403)
        self.assertEqual(self.model.objects.count(), 1)
        self.obj.refresh_from_db()
        self.assertEqual(self.obj.title, self.create_kwargs["title"])

    # ----- tulis oleh pemilik -----
    def test_owner_can_create(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(self.list_url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(self.model.objects.filter(pk=response.data["id"]).exists())

    def test_validation(self):
        self.client.force_authenticate(user=self.owner)
        for changes, field in [
            ({"title": " "}, "title"),
            ({"title": '<img src="x" onerror="alert(1)">'}, "title"),
            self.invalid_field_case,
        ]:
            response = self.client.post(self.list_url, {**self.payload, **changes}, format="json")
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertIn(field, response.data)
        self.assertEqual(self.model.objects.count(), 1)

    def test_patch_put_and_delete(self):
        self.client.force_authenticate(user=self.owner)

        response = self.client.patch(self.detail_url, self.patch_payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.obj.refresh_from_db()
        self.assertEqual(self.obj.title, self.patch_payload["title"])
        self.assertEqual(self.obj.description, self.create_kwargs["description"])  # tidak ikut berubah

        response = self.client.put(self.detail_url, {"title": "Incomplete", **self.secret}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

        response = self.client.put(self.detail_url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)

        response = self.client.delete(self.detail_url)
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(response.content, b"")
        self.assertFalse(self.model.objects.filter(pk=self.obj.id).exists())

    # ----- star -----
    def test_star_requires_login_and_toggles(self):
        # tamu tanpa token/session -> 401 (Tutorial 10)
        self.assertEqual(self.client.post(self.star_url).status_code, status.HTTP_401_UNAUTHORIZED)

        self.client.force_authenticate(user=self.visitor)
        response = self.client.post(self.star_url)
        self.assertTrue(response.data["is_starred"])
        self.assertEqual(response.data["star_count"], 1)
        response = self.client.post(self.star_url)
        self.assertFalse(response.data["is_starred"])
        self.assertEqual(response.data["star_count"], 0)

    def test_computed_fields_are_read_only(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(self.list_url, {
            **self.payload, "star_count": 99, "is_starred": True,
            "starred_by_names": "forged", "starred_by": [self.visitor.id],
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["star_count"], 0)
        self.assertFalse(response.data["is_starred"])

    # ----- method & CSRF -----
    def test_wrong_method(self):
        self.client.force_authenticate(user=self.owner)
        self.assertEqual(self.client.delete(self.list_url).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.client.force_authenticate(user=self.visitor)
        self.assertEqual(self.client.get(self.star_url).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    def test_session_write_without_csrf_is_rejected(self):
        client = APIClient(enforce_csrf_checks=True)
        self.assertTrue(client.login(username="owner", password="test-password"))
        response = client.post(self.list_url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(self.model.objects.count(), 1)

    def test_session_write_with_csrf_succeeds(self):
        client = APIClient(enforce_csrf_checks=True)
        client.login(username="owner", password="test-password")
        # Browsable API merender token CSRF sungguhan ke cookie.
        page = client.get(self.list_url, HTTP_ACCEPT="text/html")
        self.assertEqual(page.status_code, status.HTTP_200_OK)
        token = client.cookies["csrftoken"].value
        response = client.post(self.list_url, self.payload, format="json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)


class AchievementsAPITest(ResourceAPITestMixin, APITestCase):
    basename = "achievements"
    model = Achievements
    secret = {"secret_code": SECRET}
    create_kwargs = {
        "title": "Dean's List", "description": "Top students", "category": "Academic",
    }
    payload = {
        "title": "New award", "description": "A useful award", "period": "2025",
        "category": "Award", "achievements_image_url": "https://example.com/a.png",
        **secret,
    }
    patch_payload = {"title": "Changed", **secret}
    invalid_field_case = ({"achievements_image_url": "javascript:alert(1)"}, "achievements_image_url")

    def test_superuser_does_not_need_secret_code(self):
        # Hanya superuser yang boleh POST di API, dan ia sudah terautentikasi lewat
        # token, jadi kode rahasia (milik form web) tidak diwajibkan lagi.
        self.client.force_authenticate(user=self.owner)
        without = {k: v for k, v in self.payload.items() if k != "secret_code"}
        response = self.client.post(self.list_url, without, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertNotIn("secret_code", response.data)
        self.assertEqual(self.model.objects.count(), 2)

    def test_secret_code_is_not_required_when_updating(self):
        # Kode rahasia hanya untuk membuat data baru; edit dari halaman tidak mengirimnya.
        self.client.force_authenticate(user=self.owner)
        response = self.client.patch(self.detail_url, {"title": "Changed"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.obj.refresh_from_db()
        self.assertEqual(self.obj.title, "Changed")
        self.assertNotIn("secret_code", response.data)


class ExperienceAPITest(ResourceAPITestMixin, APITestCase):
    basename = "experience"
    model = Experience
    create_kwargs = {
        "title": "IT Club Vice Chair", "description": "Assisted club activities",
        "category": "part-time", "institution": "SMAN 65 JAKARTA", "period": "2024-2025",
    }
    payload = {
        "title": "New experience", "description": "Did useful things", "category": "internship",
        "institution": "Example Corp", "period": "2025",
        "logo": "/static/img/logo.png", "website": "https://example.com/",
    }
    patch_payload = {"title": "Changed"}
    invalid_field_case = ({"website": "javascript:alert(1)"}, "website")

    def test_category_display_and_unsafe_logo(self):
        response = self.client.get(self.detail_url)
        self.assertEqual(response.data["category"], "part-time")
        self.assertEqual(response.data["category_display"], "Part-Time")

        self.client.force_authenticate(user=self.owner)
        response = self.client.post(
            self.list_url, {**self.payload, "logo": "javascript:alert(1)"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("logo", response.data)


class EducationAPITest(APITestCase):
    """Tes API Education (Tugas 6) untuk keempat peran, validasi, star, dan CSRF."""

    def setUp(self):
        self.owner = User.objects.create_superuser(
            username="owner", password="test-password", email="owner@example.com",
        )
        self.editor = User.objects.create_user(
            username="editor", password="test-password", email="editor@example.com",
        )
        self.editor.groups.add(Group.objects.create(name="Editor"))
        self.visitor = User.objects.create_user(
            username="visitor", password="test-password", email="visitor@example.com",
        )

        self.obj = Education.objects.create(
            institution="Universitas Indonesia",
            degree="Ilmu Komputer",
            period="2025 - Sekarang",
            logo="/static/img/logoUI.png",
            website="https://www.ui.ac.id/",
        )
        self.list_url = reverse("api:education-list")
        self.detail_url = reverse("api:education-detail", args=[self.obj.id])
        self.star_url = reverse("api:education-star", args=[self.obj.id])

        self.payload = {
            "institution": "SMAN 65 Jakarta",
            "degree": "IPA",
            "period": "2022 - 2025",
            "logo": "/static/img/logoIT65.png",
            "website": "https://example.com/",
        }

    def assertUnchanged(self):
        """Database tidak berubah: jumlah data tetap satu dan isi aslinya utuh."""
        self.assertEqual(Education.objects.count(), 1)
        self.obj.refresh_from_db()
        self.assertEqual(self.obj.institution, "Universitas Indonesia")
        self.assertEqual(self.obj.degree, "Ilmu Komputer")

    # ----- baca -----
    def test_public_list_detail_and_no_sensitive_data(self):
        self.obj.starred_by.add(self.visitor)
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data[0]["id"], self.obj.id)
        self.assertEqual(response.data[0]["star_count"], 1)
        self.assertFalse(response.data[0]["is_starred"])
        self.assertEqual(self.client.get(self.detail_url).status_code, status.HTTP_200_OK)
        body = str(response.data)
        self.assertNotIn("visitor@example.com", body)
        self.assertNotIn("password", body)

    def test_search_by_institution(self):
        response = self.client.get(self.list_url, {"institution": "UNIVERSITAS"})
        self.assertEqual(len(response.data), 1)
        response = self.client.get(self.list_url, {"institution": "tidak-ada"})
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data, [])

    def test_missing_object_returns_404(self):
        url = reverse("api:education-detail", args=[99999])
        self.assertEqual(self.client.get(url).status_code, status.HTTP_404_NOT_FOUND)

    # ----- peran -----
    def test_guest_and_regular_user_cannot_write(self):
        # tamu -> 401 (Tutorial 10: TokenAuthentication di urutan pertama), user biasa -> 403
        for user, expected in (
            (None, status.HTTP_401_UNAUTHORIZED),
            (self.visitor, status.HTTP_403_FORBIDDEN),
        ):
            self.client.force_authenticate(user=user)
            self.assertEqual(self.client.post(self.list_url, self.payload, format="json").status_code, expected)
            self.assertEqual(self.client.put(self.detail_url, self.payload, format="json").status_code, expected)
            self.assertEqual(self.client.patch(self.detail_url, {"institution": "Hack"}, format="json").status_code, expected)
            self.assertEqual(self.client.delete(self.detail_url).status_code, expected)
        self.assertUnchanged()

    def test_staff_without_superuser_cannot_write(self):
        self.visitor.is_staff = True
        self.visitor.save()
        self.client.force_authenticate(user=self.visitor)
        response = self.client.patch(self.detail_url, {"institution": "Hack"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertUnchanged()

    def test_editor_group_cannot_write(self):
        # Group "Editor" tidak punya hak tulis di API: hanya superuser.
        self.client.force_authenticate(user=self.editor)
        self.assertEqual(self.client.post(self.list_url, self.payload, format="json").status_code, 403)
        self.assertEqual(self.client.patch(self.detail_url, {"degree": "Sistem Informasi"}, format="json").status_code, 403)
        self.assertEqual(self.client.put(self.detail_url, self.payload, format="json").status_code, 403)
        self.assertEqual(self.client.delete(self.detail_url).status_code, 403)
        self.assertUnchanged()

    def test_owner_can_create_update_and_delete(self):
        self.client.force_authenticate(user=self.owner)

        response = self.client.post(self.list_url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        new_id = response.data["id"]
        self.assertTrue(Education.objects.filter(pk=new_id, institution="SMAN 65 Jakarta").exists())

        detail = reverse("api:education-detail", args=[new_id])
        self.assertEqual(self.client.patch(detail, {"period": "2021 - 2024"}, format="json").status_code, 200)
        self.assertEqual(Education.objects.get(pk=new_id).period, "2021 - 2024")

        response = self.client.delete(detail)
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        self.assertEqual(response.content, b"")
        self.assertFalse(Education.objects.filter(pk=new_id).exists())

    # ----- validasi -----
    def test_validation_errors_return_400(self):
        self.client.force_authenticate(user=self.owner)
        cases = [
            ({"institution": "   "}, "institution"),
            ({"institution": "<b></b>"}, "institution"),
            ({"degree": "<script></script>"}, "degree"),
            ({"website": "javascript:alert(1)"}, "website"),
            ({"logo": "javascript:alert(1)"}, "logo"),
        ]
        for changes, field in cases:
            response = self.client.post(self.list_url, {**self.payload, **changes}, format="json")
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, changes)
            self.assertIn(field, response.data)
        self.assertEqual(Education.objects.count(), 1)

    def test_put_with_missing_fields_returns_400(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.put(self.detail_url, {"institution": "Saja"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertUnchanged()

    def test_html_tags_are_stripped_before_saving(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(
            self.list_url, {**self.payload, "institution": "<b>UGM</b>"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Education.objects.get(pk=response.data["id"]).institution, "UGM")

    def test_logo_and_website_are_optional_and_long_url_is_accepted(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(
            self.list_url, {**self.payload, "logo": "", "website": ""}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        long_logo = "https://example.com/" + "a" * 100 + ".png"
        response = self.client.post(self.list_url, {**self.payload, "logo": long_logo}, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    # ----- star -----
    def test_star_requires_login_and_toggles(self):
        self.assertEqual(self.client.post(self.star_url).status_code, status.HTTP_401_UNAUTHORIZED)
        self.assertEqual(self.obj.starred_by.count(), 0)

        self.client.force_authenticate(user=self.visitor)
        response = self.client.post(self.star_url)
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertTrue(response.data["is_starred"])
        self.assertEqual(response.data["star_count"], 1)
        self.assertTrue(self.obj.starred_by.filter(pk=self.visitor.pk).exists())

        response = self.client.post(self.star_url)
        self.assertFalse(response.data["is_starred"])
        self.assertEqual(response.data["star_count"], 0)
        self.assertEqual(self.obj.starred_by.count(), 0)

    def test_star_uses_request_user_and_computed_fields_are_read_only(self):
        self.client.force_authenticate(user=self.owner)
        response = self.client.post(self.list_url, {
            **self.payload, "star_count": 99, "is_starred": True,
            "starred_by_names": "forged", "starred_by": [self.visitor.id],
        }, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(response.data["star_count"], 0)
        self.assertFalse(response.data["is_starred"])
        self.assertEqual(Education.objects.get(pk=response.data["id"]).starred_by.count(), 0)

        # Star selalu atas nama akun yang login, bukan data kiriman klien.
        self.client.force_authenticate(user=self.visitor)
        self.client.post(self.star_url, {"user": self.owner.id}, format="json")
        self.assertEqual(list(self.obj.starred_by.all()), [self.visitor])

    def test_wrong_methods_return_405(self):
        self.client.force_authenticate(user=self.owner)
        self.assertEqual(self.client.delete(self.list_url).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)
        self.assertEqual(self.client.get(self.star_url).status_code, status.HTTP_405_METHOD_NOT_ALLOWED)

    # ----- CSRF -----
    def test_session_write_without_csrf_token_is_rejected(self):
        client = APIClient(enforce_csrf_checks=True)
        self.assertTrue(client.login(username="owner", password="test-password"))
        response = client.post(self.list_url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Education.objects.count(), 1)

        response = client.delete(self.detail_url)
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Education.objects.count(), 1)

    def test_session_write_with_csrf_token_succeeds(self):
        client = APIClient(enforce_csrf_checks=True)
        client.login(username="owner", password="test-password")
        # Halaman Education memuat {% csrf_token %}, sehingga cookie csrftoken terpasang.
        page = client.get(reverse("main:show_education"))
        self.assertEqual(page.status_code, status.HTTP_200_OK)
        token = client.cookies["csrftoken"].value
        response = client.post(self.list_url, self.payload, format="json", HTTP_X_CSRFTOKEN=token)
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(Education.objects.count(), 2)

class TokenAuthAPITests(APITestCase):
    """Tutorial 10: login token + logout untuk klien mobile (Flutter)."""

    def setUp(self):
        self.owner = User.objects.create_superuser(
            username="owner", password="test-password", email="owner@example.com",
        )
        self.token_url = reverse("api:api_token_auth")
        self.logout_url = reverse("api:api_logout")
        self.list_url = reverse("api:achievements-list")

    def _get_token(self):
        response = self.client.post(
            self.token_url,
            {"username": "owner", "password": "test-password"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        return response.data["token"]

    def test_obtain_token_with_valid_and_invalid_credentials(self):
        self.assertTrue(self._get_token())
        response = self.client.post(
            self.token_url, {"username": "owner", "password": "salah"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_invalid_token_returns_401(self):
        self.client.credentials(HTTP_AUTHORIZATION="Token tokenpalsu")
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_requires_authentication(self):
        response = self.client.post(self.logout_url)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_logout_revokes_token(self):
        token = self._get_token()
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        response = self.client.post(self.logout_url)
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)
        # token sudah dihapus, jadi dipakai lagi harus ditolak
        response = self.client.get(self.list_url)
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_token_header_allows_owner_to_write(self):
        # POST dengan "Authorization: Token <key>" harus diterima (bukan 403)
        token = self._get_token()
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        response = self.client.post(
            reverse("api:experience-list"),
            {
                "title": "Magang Token", "institution": "PT Contoh", "period": "2026",
                "category": "internship", "description": "Dibuat lewat token",
                "logo": "", "website": "",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertTrue(Experience.objects.filter(title="Magang Token").exists())

    def test_token_of_regular_user_cannot_write(self):
        # token valid tapi bukan superuser -> sudah terautentikasi, jadi 403 (bukan 401)
        visitor = User.objects.create_user(username="visitor", password="test-password")
        token = Token.objects.create(user=visitor)
        self.client.credentials(HTTP_AUTHORIZATION=f"Token {token.key}")
        response = self.client.post(
            reverse("api:experience-list"), {"title": "Hack"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_403_FORBIDDEN)
        self.assertEqual(Experience.objects.count(), 0)

    def test_logout_with_session_login_returns_204(self):
        # login lewat session: request.auth = None, jadi tidak ada token yang dihapus
        self.assertTrue(self.client.login(username="owner", password="test-password"))
        response = self.client.post(self.logout_url)
        self.assertEqual(response.status_code, status.HTTP_204_NO_CONTENT)


class RegisterAPITests(APITestCase):
    """POST /api/v1/auth/register/ - dipakai layar Daftar Akun di aplikasi Flutter."""

    def setUp(self):
        self.url = reverse("api:api_register")
        self.payload = {
            "full_name": "Alisa Selvia Saharani",
            "email": "alisa@example.com",
            "username": "alisa",
            "password": "KataSandiKuat123",
        }

    def test_register_creates_user_without_login(self):
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        user = User.objects.get(username="alisa")
        self.assertEqual(user.first_name, "Alisa")
        self.assertEqual(user.last_name, "Selvia Saharani")
        self.assertEqual(user.email, "alisa@example.com")
        self.assertTrue(user.check_password("KataSandiKuat123"))  # tersimpan ter-hash
        self.assertFalse(user.is_superuser)
        self.assertNotIn("password", response.data)

    def test_registered_user_can_get_token(self):
        self.client.post(self.url, self.payload, format="json")
        response = self.client.post(
            reverse("api:api_token_auth"),
            {"username": "alisa", "password": "KataSandiKuat123"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("token", response.data)

    def test_duplicate_username_is_case_insensitive(self):
        User.objects.create_user(username="Alisa", password="x-password-1")
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("username", response.data)

    def test_duplicate_email_is_rejected(self):
        User.objects.create_user(
            username="lain", email="ALISA@example.com", password="x-password-1",
        )
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("email", response.data)

    def test_weak_password_is_rejected(self):
        for weak in ("12345678", "password"):
            response = self.client.post(
                self.url, {**self.payload, "password": weak}, format="json",
            )
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
            self.assertIn("password", response.data)
        self.assertFalse(User.objects.filter(username="alisa").exists())

    def test_missing_fields_are_rejected(self):
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        for field in ("full_name", "email", "username", "password"):
            self.assertIn(field, response.data)

    def test_html_tags_are_stripped_from_full_name(self):
        response = self.client.post(
            self.url, {**self.payload, "full_name": "<b>Alisa</b> S"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(User.objects.get(username="alisa").first_name, "Alisa")

    def test_get_is_not_allowed(self):
        self.assertEqual(
            self.client.get(self.url).status_code, status.HTTP_405_METHOD_NOT_ALLOWED,
        )


class PasswordResetAPITests(APITestCase):
    """Alur Lupa Kata Sandi: minta kode lewat email, lalu ganti sandi dengan kode itu."""

    def setUp(self):
        cache.clear()  # throttle memakai cache; bersihkan supaya tes tidak saling mempengaruhi
        self.user = User.objects.create_user(
            username="alisa", email="alisa@example.com", password="SandiLama12345",
        )
        self.request_url = reverse("api:api_password_reset")
        self.confirm_url = reverse("api:api_password_reset_confirm")

    def _request_code(self):
        self.client.post(self.request_url, {"email": "alisa@example.com"}, format="json")
        body = mail.outbox[-1].body
        # kode berbentuk <uid>.<token> dan ada di baris sendiri
        return next(line for line in body.splitlines() if "." in line and " " not in line)

    def test_request_sends_email_with_code(self):
        response = self.client.post(
            self.request_url, {"email": "ALISA@example.com"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["alisa@example.com"])

    def test_unknown_email_gets_same_response_and_no_email(self):
        response = self.client.post(
            self.request_url, {"email": "tidak-ada@example.com"}, format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(len(mail.outbox), 0)

    def test_invalid_email_format_is_rejected(self):
        response = self.client.post(self.request_url, {"email": "bukan-email"}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_confirm_changes_password(self):
        uid, token = self._request_code().split(".", 1)
        response = self.client.post(
            self.confirm_url,
            {"uid": uid, "token": token, "new_password": "SandiBaru98765"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("SandiBaru98765"))

    def test_code_cannot_be_reused(self):
        uid, token = self._request_code().split(".", 1)
        payload = {"uid": uid, "token": token, "new_password": "SandiBaru98765"}
        self.assertEqual(
            self.client.post(self.confirm_url, payload, format="json").status_code, 200,
        )
        again = self.client.post(
            self.confirm_url, {**payload, "new_password": "SandiLain98765"}, format="json",
        )
        self.assertEqual(again.status_code, status.HTTP_400_BAD_REQUEST)

    def test_wrong_token_is_rejected(self):
        uid, _ = self._request_code().split(".", 1)
        response = self.client.post(
            self.confirm_url,
            {"uid": uid, "token": "salah-token", "new_password": "SandiBaru98765"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.user.refresh_from_db()
        self.assertTrue(self.user.check_password("SandiLama12345"))

    def test_garbage_uid_is_rejected_not_500(self):
        response = self.client.post(
            self.confirm_url,
            {"uid": "###", "token": "x", "new_password": "SandiBaru98765"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_weak_new_password_is_rejected(self):
        uid, token = self._request_code().split(".", 1)
        response = self.client.post(
            self.confirm_url,
            {"uid": uid, "token": token, "new_password": "12345678"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("new_password", response.data)


@override_settings(GOOGLE_CLIENT_IDS=["web-client-id"])
class GoogleLoginAPITests(APITestCase):
    """POST /api/v1/auth/google/ - verifikasi ke Google dipalsukan lewat mock."""

    def setUp(self):
        cache.clear()
        self.url = reverse("api:api_google_login")
        self.info = {
            "email": "Alisa.G@gmail.com", "email_verified": True,
            "given_name": "Alisa", "family_name": "Selvia", "aud": "web-client-id",
        }

    def _post(self, info=None, error=None):
        target = "main.api_views.verify_google_id_token"
        with mock.patch(target, side_effect=error, return_value=info or self.info):
            return self.client.post(self.url, {"id_token": "abc"}, format="json")

    def test_new_google_user_is_created_and_gets_token(self):
        response = self._post()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        user = User.objects.get(email="alisa.g@gmail.com")
        self.assertEqual(user.username, "alisa.g")
        self.assertFalse(user.has_usable_password())
        self.assertEqual(response.data["token"], Token.objects.get(user=user).key)

    def test_existing_user_with_same_email_is_reused(self):
        existing = User.objects.create_user(
            username="alisa", email="alisa.g@gmail.com", password="SandiLama12345",
        )
        response = self._post()
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(User.objects.count(), 1)
        self.assertEqual(response.data["token"], Token.objects.get(user=existing).key)

    def test_username_collision_gets_suffix(self):
        User.objects.create_user(username="alisa.g", password="SandiLama12345")
        self._post()
        self.assertTrue(User.objects.filter(username="alisa.g1").exists())

    def test_invalid_google_token_is_rejected(self):
        response = self._post(error=ValueError("bad"))
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertEqual(User.objects.count(), 0)

    def test_missing_id_token_is_rejected(self):
        response = self.client.post(self.url, {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_google_unreachable_returns_503_with_message(self):
        from main.google_auth import GoogleUnreachable

        response = self._post(error=GoogleUnreachable("blocked"))
        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertIn("menghubungi Google", response.data["detail"])
        self.assertEqual(User.objects.count(), 0)

    @override_settings(GOOGLE_CLIENT_IDS=[])
    def test_not_configured_returns_503(self):
        response = self._post()
        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)


class GoogleVerifyHelperTests(APITestCase):
    """verify_google_id_token: cek audience dan email terverifikasi."""

    def _verify(self, info):
        from main.google_auth import verify_google_id_token

        with mock.patch("main.google_auth.id_token.verify_oauth2_token", return_value=info):
            return verify_google_id_token("abc", ["web-client-id"])

    def test_valid_token_returns_info(self):
        info = {"email": "a@b.com", "email_verified": True, "aud": "web-client-id"}
        self.assertEqual(self._verify(info), info)

    def test_wrong_audience_is_rejected(self):
        with self.assertRaises(ValueError):
            self._verify({"email": "a@b.com", "email_verified": True, "aud": "lain"})

    def test_transport_error_becomes_google_unreachable(self):
        from google.auth.exceptions import TransportError

        from main.google_auth import GoogleUnreachable, verify_google_id_token

        target = "main.google_auth.id_token.verify_oauth2_token"
        with mock.patch(target, side_effect=TransportError("offline")):
            with self.assertRaises(GoogleUnreachable):
                verify_google_id_token("abc", ["web-client-id"])

    def test_clock_skew_tolerance_is_passed_to_google(self):
        from main.google_auth import CLOCK_SKEW_SECONDS, verify_google_id_token

        info = {"email": "a@b.com", "email_verified": True, "aud": "web-client-id"}
        target = "main.google_auth.id_token.verify_oauth2_token"
        with mock.patch(target, return_value=info) as verify:
            verify_google_id_token("abc", ["web-client-id"])
        self.assertEqual(verify.call_args.kwargs["clock_skew_in_seconds"], CLOCK_SKEW_SECONDS)

    def test_unverified_email_is_rejected(self):
        with self.assertRaises(ValueError):
            self._verify({"email": "a@b.com", "email_verified": False, "aud": "web-client-id"})


class AccountMeAPITests(APITestCase):
    """GET/PATCH /api/v1/auth/me/ untuk layar Akun & Profil."""

    def setUp(self):
        self.user = User.objects.create_user(
            username="alisa", email="alisa@example.com", password="rahasia-123"
        )
        self.url = reverse("api:api_me")

    def test_requires_login(self):
        self.assertEqual(self.client.get(self.url).status_code, status.HTTP_401_UNAUTHORIZED)

    def test_get_returns_account(self):
        self.client.force_authenticate(self.user)
        data = self.client.get(self.url).json()
        self.assertEqual(data["username"], "alisa")
        self.assertEqual(data["email"], "alisa@example.com")
        self.assertFalse(data["is_superuser"])

    def test_get_reports_superuser_flag(self):
        admin = User.objects.create_superuser(
            username="owner", email="owner@example.com", password="rahasia-123"
        )
        self.client.force_authenticate(admin)
        self.assertTrue(self.client.get(self.url).json()["is_superuser"])

    def test_patch_updates_full_name_only(self):
        self.client.force_authenticate(self.user)
        response = self.client.patch(
            self.url, {"full_name": "Alisa Selvia", "username": "x"}, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.user.refresh_from_db()
        self.assertEqual(self.user.get_full_name(), "Alisa Selvia")
        self.assertEqual(self.user.username, "alisa")

    def test_patch_rejects_empty_name(self):
        self.client.force_authenticate(self.user)
        response = self.client.patch(self.url, {"full_name": "  "}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)


@override_settings(CONTACT_RECIPIENT_EMAIL="owner@example.com")
class ContactAPITests(APITestCase):
    """Form Contact Me: pesan pengunjung diteruskan ke email pemilik."""

    def setUp(self):
        cache.clear()  # throttle memakai cache
        self.url = reverse("api:api_contact")
        self.payload = {
            "name": "Budi Santoso",
            "email": "budi@example.com",
            "message": "Halo, saya tertarik berkolaborasi.",
        }

    def test_sends_email_to_owner_with_reply_to(self):
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(len(mail.outbox), 1)
        sent = mail.outbox[0]
        self.assertEqual(sent.to, ["owner@example.com"])
        self.assertEqual(sent.reply_to, ["budi@example.com"])
        self.assertIn("Budi Santoso", sent.subject)
        self.assertIn("Halo, saya tertarik berkolaborasi.", sent.body)
        self.assertIn("budi@example.com", sent.body)

    def test_no_login_required(self):
        # Tanpa token pun tetap diterima (pengunjung umum).
        response = APIClient().post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)

    def test_invalid_data_is_rejected(self):
        for bad in (
            {**self.payload, "email": "bukan-email"},
            {**self.payload, "name": ""},
            {**self.payload, "message": ""},
            {**self.payload, "message": "x" * 501},
            {**self.payload, "name": "n" * 101},
        ):
            response = self.client.post(self.url, bad, format="json")
            self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST, bad)
        self.assertEqual(len(mail.outbox), 0)

    def test_newline_in_name_cannot_inject_headers(self):
        payload = {**self.payload, "name": "Budi\nBcc: korban@example.com"}
        response = self.client.post(self.url, payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertNotIn("\n", mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].bcc, [])

    @override_settings(CONTACT_RECIPIENT_EMAIL="")
    def test_missing_recipient_returns_503(self):
        response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_503_SERVICE_UNAVAILABLE)
        self.assertEqual(len(mail.outbox), 0)

    def test_email_failure_returns_502(self):
        with mock.patch("main.api_views.EmailMessage.send", side_effect=OSError("smtp down")):
            response = self.client.post(self.url, self.payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_502_BAD_GATEWAY)

    def test_get_is_not_allowed(self):
        self.assertEqual(
            self.client.get(self.url).status_code, status.HTTP_405_METHOD_NOT_ALLOWED,
        )
