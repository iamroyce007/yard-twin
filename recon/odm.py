"""Level L2: drone survey -> OpenDroneMap -> orthophoto + DSM + textured mesh (docs/DRONE_SURVEY.md).

Not run here (needs the flight images). When ODM outputs exist in data/drone/, recon.build uses the
orthophoto as the ground texture and the DSM as terrain.

  python -m recon.odm --images D:/flight1    prints the docker command
"""
from __future__ import annotations

import argparse

from twin.geo import DATA

DRONE = DATA / "drone"


def outputs() -> dict:
    o = dict(orthophoto=DRONE / "odm_orthophoto.tif", dsm=DRONE / "dsm.tif", mesh=DRONE / "odm_textured_model_geo.obj")
    return {k: v for k, v in o.items() if v.exists()}


def command(images: str) -> str:
    return (f'docker run -ti --rm -v "{images}":/datasets/code/images -v "{DRONE}":/datasets/code/odm_out '
            "opendronemap/odm --project-path /datasets --dsm --orthophoto-resolution 2 --dem-resolution 5 "
            "--feature-quality high --pc-quality high --use-3dmesh --gcp /datasets/code/images/gcp_list.txt")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--images", required=True)
    print(command(ap.parse_args().images))
