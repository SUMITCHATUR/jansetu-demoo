from io import BytesIO
from pathlib import Path
import sys

from fastapi.testclient import TestClient
from PIL import Image
import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

_BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

import evidence_storage  # noqa: E402
import models  # noqa: E402
from database import Base, get_db  # noqa: E402
from conftest import authorize_test_admin, post_confirmed_grievance  # noqa: E402
from main import app  # noqa: E402


def _image_bytes(image_format="PNG"):
    output = BytesIO()
    Image.new("RGB", (4, 3), color=(30, 120, 80)).save(output, format=image_format)
    return output.getvalue()


def _jpeg_with_exif():
    output = BytesIO()
    exif = Image.Exif()
    exif[0x010F] = "Synthetic camera metadata"
    Image.new("RGB", (4, 3), color=(30, 120, 80)).save(output, format="JPEG", exif=exif)
    return output.getvalue()


@pytest.fixture()
def photo_api(tmp_path, monkeypatch):
    test_engine = create_engine(
        f"sqlite:///{tmp_path / 'photo_evidence_test.db'}",
        connect_args={"check_same_thread": False},
    )
    Base.metadata.create_all(bind=test_engine)
    session_factory = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)

    def override_get_db():
        with session_factory() as db:
            yield db

    previous_override = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = override_get_db
    monkeypatch.setenv("ADMIN_API_KEY", "photo-test-admin-key")
    monkeypatch.setattr(evidence_storage, "EVIDENCE_STORAGE_DIR", tmp_path / "private-evidence")
    try:
        with TestClient(app) as client:
            authorize_test_admin(client, session_factory)
            yield client, session_factory, tmp_path / "private-evidence"
    finally:
        if previous_override is None:
            app.dependency_overrides.pop(get_db, None)
        else:
            app.dependency_overrides[get_db] = previous_override
        test_engine.dispose()


def test_three_private_images_are_attached_and_officer_access_is_protected(photo_api):
    client, session_factory, storage_dir = photo_api
    files = [
        ("photos", ("road.jpg", _image_bytes("JPEG"), "image/jpeg")),
        ("photos", ("drain.png", _image_bytes("PNG"), "image/png")),
        ("photos", ("street.webp", _image_bytes("WEBP"), "image/webp")),
    ]
    submission = {
            "complaint_text": "A damaged road needs repair near the market.",
            "location": "Ward 4, Main Road",
            "landmark": "Near the central bus stand",
            "citizen_category": "Roads",
            "suggested_category": "Roads",
            "reported_severity": "2",
            "reported_urgency": "1",
            "reported_affected_population": "1",
        }
    response = post_confirmed_grievance(
        client,
        submission,
        data=submission,
        files=files,
    )

    assert response.status_code == 201
    grievance = response.json()
    assert set(grievance) == {
        "grievance_id",
        "category",
        "department",
        "status",
        "created_at",
        "tracking_credential",
    }
    assert len(grievance["tracking_credential"]) >= 40
    assert "evidence" not in grievance
    grievance_id = grievance["grievance_id"]

    with session_factory() as db:
        registered = (
            db.query(models.Grievance)
            .filter(models.Grievance.grievance_id == grievance_id)
            .one()
        )
        assert registered.landmark == "Near the central bus stand"
        assert registered.citizen_category == "Roads"
        assert registered.priority_assessment["total_score"] == 4
        assert registered.priority_assessment["assessment_status"] == "COMPLETE"

    unauthorized = client.get(
        f"/admin/grievances/{grievance_id}/evidence",
        headers={"Authorization": ""},
    )
    assert unauthorized.status_code == 401

    evidence_response = client.get(
        f"/admin/grievances/{grievance_id}/evidence",
    )
    assert evidence_response.status_code == 200
    metadata = evidence_response.json()
    assert len(metadata) == 3
    assert all("storage_name" not in item and "sha256" not in item for item in metadata)

    unauthorized_image = client.get(
        f"/admin/grievances/{grievance_id}/evidence/{metadata[0]['evidence_id']}",
        headers={"Authorization": ""},
    )
    assert unauthorized_image.status_code == 401
    image_response = client.get(
        f"/admin/grievances/{grievance_id}/evidence/{metadata[0]['evidence_id']}",
    )
    assert image_response.status_code == 200
    assert image_response.headers["content-type"].startswith("image/")
    assert image_response.headers["cache-control"] == "private, no-store"
    cross_grievance_response = client.get(
        f"/admin/grievances/GRV-OTHER/evidence/{metadata[0]['evidence_id']}",
    )
    assert cross_grievance_response.status_code == 404
    with Image.open(BytesIO(image_response.content)) as image:
        image.verify()

    db = session_factory()
    try:
        attached = (
            db.query(models.GrievanceEvidence)
            .filter(models.GrievanceEvidence.grievance_id == grievance_id)
            .all()
        )
        audit = (
            db.query(models.AuditLog)
            .filter(
                models.AuditLog.entity_id == grievance_id,
                models.AuditLog.action == "GRIEVANCE_EVIDENCE_UPLOADED",
            )
            .one()
        )
        assert len(attached) == 3
        assert len({item.storage_name for item in attached}) == 3
        assert all((storage_dir / item.storage_name).is_file() for item in attached)
        assert audit.details == "Photo evidence attached; count=3."
    finally:
        db.close()


@pytest.mark.parametrize(
    ("filename", "content", "content_type", "expected_status"),
    [
        ("document.pdf", _image_bytes("JPEG"), "image/jpeg", 415),
        ("broken.jpg", b"not an image", "image/jpeg", 415),
        (
            "large.jpg",
            b"\xff\xd8\xff" + b"x" * evidence_storage.MAX_EVIDENCE_FILE_SIZE_BYTES,
            "image/jpeg",
            413,
        ),
    ],
)
def test_rejects_invalid_or_oversized_photos(
    photo_api, filename, content, content_type, expected_status
):
    client, _, _ = photo_api
    submission = {
            "complaint_text": "A damaged road needs repair near the market.",
            "location": "Ward 4",
        }
    response = post_confirmed_grievance(
        client,
        submission,
        data=submission,
        files=[("photos", (filename, content, content_type))],
    )
    assert response.status_code == expected_status


def test_rejects_more_than_three_photos_without_registering_a_grievance(photo_api):
    client, session_factory, _ = photo_api
    files = [
        ("photos", (f"road-{index}.png", _image_bytes(), "image/png"))
        for index in range(4)
    ]
    submission = {
            "complaint_text": "A damaged road needs repair near the market.",
            "location": "Ward 4",
        }
    response = post_confirmed_grievance(
        client,
        submission,
        data=submission,
        files=files,
    )

    assert response.status_code == 413
    db = session_factory()
    try:
        assert db.query(models.Grievance).count() == 0
    finally:
        db.close()


def test_image_reencoding_strips_embedded_metadata(photo_api):
    client, _, _ = photo_api
    submission = {
            "complaint_text": "A damaged road needs repair near the market.",
            "location": "Ward 4",
        }
    response = post_confirmed_grievance(
        client,
        submission,
        data=submission,
        files=[("photos", ("road.jpg", _jpeg_with_exif(), "image/jpeg"))],
    )
    assert response.status_code == 201
    grievance_id = response.json()["grievance_id"]
    metadata = client.get(
        f"/admin/grievances/{grievance_id}/evidence",
        headers={"X-Admin-Key": "photo-test-admin-key"},
    ).json()
    image_response = client.get(
        f"/admin/grievances/{grievance_id}/evidence/{metadata[0]['evidence_id']}",
        headers={"X-Admin-Key": "photo-test-admin-key"},
    )

    assert image_response.status_code == 200
    with Image.open(BytesIO(image_response.content)) as image:
        assert not image.getexif()


def test_total_multipart_request_size_is_bounded(photo_api):
    client, _, _ = photo_api
    oversized_body = b"x" * (evidence_storage.MAX_EVIDENCE_REQUEST_SIZE_BYTES + 1)
    response = client.post(
        "/grievances",
        content=oversized_body,
        headers={"Content-Type": "multipart/form-data; boundary=unused"},
    )
    assert response.status_code == 413


def test_existing_json_grievance_registration_still_works_without_photos(photo_api):
    client, _, _ = photo_api
    response = post_confirmed_grievance(
        client,
        {
            "complaint_text": "The water supply has stopped in Ward 4.",
            "location": "Ward 4",
        },
    )

    assert response.status_code == 201
    assert response.json()["grievance_id"]
    assert "landmark" not in response.json()
