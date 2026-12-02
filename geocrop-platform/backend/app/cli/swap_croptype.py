"""One-off migration: InceptionTime becomes the crop-type model; the Random Forest is kept as a backup.

    python -m app.cli.swap_croptype

Registers both plug-ins and credits every existing crop-type result (all made by the Random Forest) to the
backup model, renaming those layers. Safe to run more than once.
"""
from sqlalchemy import select

from app.db.models import Layer, Model, ModelRun
from app.db.session import SessionLocal
from app.services.models_sync import sync_models


def main() -> None:
    db = SessionLocal()
    for e in sync_models(db):
        print("registry warning:", e)
    new = db.scalar(select(Model).where(Model.key == "croptype"))
    old = db.scalar(select(Model).where(Model.key == "croptype_rf_legacy"))
    if not new or not old:
        raise SystemExit("Both crop-type plug-ins must be registered (check the registry warnings above).")
    moved = 0
    for run in db.scalars(select(ModelRun).where(ModelRun.model_id == new.id)).all():
        if (((run.metrics or {}).get("training") or {}).get("split") or "").startswith("Test A"):
            continue                                   # produced by InceptionTime
        run.model_id = old.id
        for layer in db.scalars(select(Layer).where(Layer.run_id == run.id, Layer.kind == "croptype")).all():
            layer.name = old.name
        moved += 1
    db.commit()
    print(f"Crop-type runs credited to the previous model (backup): {moved}")
    db.close()


if __name__ == "__main__":
    main()
