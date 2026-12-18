import pytest

from nimbusdesk.agent.business_rules import (
    check_upload_feasibility,
    to_mib,
)


DOCUMENTS = [
    {
        "document_id": "upload_limits",
        "version": "2",
        "chunk_id": 0,
        "source_kind": "manual",
        "text": (
            "Максимальный размер одного файла: "
            "Starter — 100 МиБ, Team — 1024 МиБ, "
            "Business — 10240 МиБ."
        ),
    }
]


def make_account(
    plan="Team",
    used=480,
    limit=500,
):
    return {
        "plan": plan,
        "storage_used_gib": used,
        "storage_limit_gib": limit,
    }


@pytest.mark.parametrize(
    "value, unit, expected",
    [
        ("1", "ГиБ", 1024),
        ("2", "ГиБ", 2048),
        ("512", "МиБ", 512),
        ("0,5", "ГиБ", 512),
    ],
)
def test_size_conversion(value, unit, expected):
    assert to_mib(value, unit) == expected


@pytest.mark.parametrize(
    "query, account, expected",
    [
        (
            "Могу ли я загрузить файл 2 ГиБ?",
            make_account(),
            "Нет, размер файла превышает",
        ),
        (
            "Могу ли я загрузить файл 1 ГиБ?",
            make_account(),
            "Да, файл соответствует",
        ),
        (
            "Можно ли загрузить файл 512 МиБ?",
            make_account(used=500),
            "Нет, недостаточно свободного места",
        ),
        (
            "Могу ли я загрузить файл 5 ГиБ?",
            make_account(
                plan="Business",
                used=1200,
                limit=5000,
            ),
            "Да, файл соответствует",
        ),
    ],
)
def test_upload_feasibility(query, account, expected):
    answer = check_upload_feasibility(
        query,
        account,
        DOCUMENTS,
    )

    assert answer is not None
    assert answer.startswith(expected)


def test_missing_document():
    answer = check_upload_feasibility(
        "Могу ли я загрузить файл 1 ГиБ?",
        make_account(),
        [],
    )

    assert answer is None


def test_unrelated_question():
    answer = check_upload_feasibility(
        "Какой у меня тариф?",
        make_account(),
        DOCUMENTS,
    )

    assert answer is None