from fastapi import APIRouter

from app.domain.geo import CITY_CENTRES, LOCALITIES
from app.schemas import CityInfo

router = APIRouter(tags=["meta"])


@router.get("/cities")
async def cities() -> list[CityInfo]:
    """Supported cities and the localities the address lookup knows (for the signup form)."""
    return [
        CityInfo(name=name, lat=lat, lng=lng, localities=sorted(LOCALITIES[name]))
        for name, (lat, lng) in CITY_CENTRES.items()
    ]
