import asyncio

import pytest
from fastapi import HTTPException

import main


SUPER_ADMIN = {"id": 1, "username": "root", "role": "super_admin"}
ADMIN = {"id": 2, "username": "alice", "role": "admin"}


def _set_users(monkeypatch):
    monkeypatch.setattr(main.database, "get_all_users", lambda: [SUPER_ADMIN, ADMIN])


def test_super_admin_role_cannot_be_modified(monkeypatch):
    _set_users(monkeypatch)
    monkeypatch.setattr(
        main.database,
        "update_user_role",
        lambda *_: pytest.fail("locked super administrator must not be updated"),
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(main.api_update_user_role(
            main.UserRoleUpdate(user_id=1, role="admin"), SUPER_ADMIN,
        ))

    assert error.value.status_code == 400
    assert error.value.detail == "超级管理员角色不可修改"


def test_another_super_admin_cannot_be_created(monkeypatch):
    _set_users(monkeypatch)
    monkeypatch.setattr(
        main.database,
        "update_user_role",
        lambda *_: pytest.fail("a second super administrator must not be created"),
    )

    with pytest.raises(HTTPException) as error:
        asyncio.run(main.api_update_user_role(
            main.UserRoleUpdate(user_id=2, role="super_admin"), SUPER_ADMIN,
        ))

    assert error.value.status_code == 400
    assert error.value.detail == "系统仅允许一个超级管理员"


def test_non_super_admin_role_can_still_be_updated(monkeypatch):
    _set_users(monkeypatch)
    updates = []
    monkeypatch.setattr(
        main.database, "update_user_role",
        lambda user_id, role: updates.append((user_id, role)) or True,
    )

    result = asyncio.run(main.api_update_user_role(
        main.UserRoleUpdate(user_id=2, role="reviewer"), SUPER_ADMIN,
    ))

    assert result == {"success": True}
    assert updates == [(2, "reviewer")]
