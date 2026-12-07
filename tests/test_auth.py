import pytest

from examaru.auth import UserError, authenticate, create_user, set_password


def test_create_and_authenticate(db):
    create_user(db, "Dominik", "secret-pass", is_admin=True)
    db.commit()
    user = authenticate(db, "dominik", "secret-pass")
    assert user is not None and user.is_admin
    assert user.last_login_at is not None
    assert authenticate(db, "dominik", "wrong") is None
    assert authenticate(db, "nobody", "secret-pass") is None


def test_duplicate_and_short_password(db):
    create_user(db, "anna", "longenough")
    with pytest.raises(UserError):
        create_user(db, "ANNA", "longenough")
    with pytest.raises(UserError):
        create_user(db, "bob", "short")


def test_inactive_user_cannot_login(db):
    user = create_user(db, "carl", "longenough")
    user.is_active = False
    assert authenticate(db, "carl", "longenough") is None


def test_set_password(db):
    user = create_user(db, "dora", "longenough")
    set_password(user, "another-pass")
    assert authenticate(db, "dora", "another-pass") is not None
