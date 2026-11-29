from rest_framework.permissions import BasePermission, SAFE_METHODS


class IsSuperuserOrReadOnly(BasePermission):
    """
    Permission untuk semua endpoint portfolio (Achievements, Experience, Education).

    Pembagian peran di API (dipakai aplikasi Flutter, Assignment 9):
    - pengunjung / belum login : hanya boleh membaca (GET, HEAD, OPTIONS)
    - user login biasa         : hanya boleh membaca
    - superuser (pemilik)      : boleh membaca + menambah (POST) + mengubah
                                 (PUT/PATCH) + menghapus (DELETE)

    Group "Editor" tidak lagi dipakai di API: tambah, edit, dan hapus murni
    hanya untuk superuser. (Halaman web Django tetap memakai aturan Tugas 4.)

    Respons penolakan: tamu / token salah -> 401 (TokenAuthentication ada di
    urutan pertama), user login non-superuser -> 403.
    """

    message = "Only the portfolio owner (superuser) can change this data."

    def has_permission(self, request, view):
        # method yang cuma baca (GET/HEAD/OPTIONS) boleh buat siapa saja
        if request.method in SAFE_METHODS:
            return True

        # selain itu: wajib login DAN superuser
        user = request.user
        return bool(user and user.is_authenticated and user.is_superuser)
