from decimal import Decimal
from typing import Annotated, Literal
from pydantic import BaseModel, ConfigDict, Field, AliasChoices, model_validator

Money = Annotated[Decimal, Field(gt=0, max_digits=12, decimal_places=2)]
Id = Annotated[str, Field(min_length=1, max_length=128, pattern=r'^\S+$')]
Count = Annotated[int, Field(strict=True, ge=0, le=500)]


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Point(Body):
    lat: float = Field(strict=True, ge=-90, le=90)
    lng: float = Field(strict=True, ge=-180, le=180)


class Actors(Body):
    riders: Count = 0
    restaurants: Count = 0
    customers: Count = 0
    near: Point
    rider_capacity: int = Field(default=2, strict=True, ge=1, le=20)


class Item(Body):
    name: str = Field(min_length=1, max_length=120)
    quantity: int = Field(strict=True, ge=1, le=1000, validation_alias=AliasChoices("quantity","qty"))
    price: Money = Field(validation_alias=AliasChoices("price","unit_price"))


class Create(Body):
    restaurant_id: Id
    delivery_location: Point = Field(validation_alias=AliasChoices("delivery_location","dropoff","delivery","dropoff_location"))
    total: Money | None = None
    items: list[Item] = Field(default_factory=list, max_length=100)

    @model_validator(mode="after")
    def compute(self):
        if self.items:
            amount = sum(x.price*x.quantity for x in self.items)
            if amount >= 10**10 or (self.total is not None and self.total != amount):
                raise ValueError("Invalid total")
            self.total = amount
        if self.total is None:
            raise ValueError("Missing total or items")
        return self


class Change(Body):
    status: Literal["ACCEPTED","READY","PICKED_UP","DELIVERED","CANCELLED"]


class Data(Body):
    order_id: Id
    amount: Money


class Payment(Body):
    id: Id
    type: Literal["payment.succeeded"]
    data: Data


class Question(Body):
    order_id: Id
    question: str = Field(min_length=1, max_length=1000, pattern=r'\S', validation_alias=AliasChoices("question","message"))
