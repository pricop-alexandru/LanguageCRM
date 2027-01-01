from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session

from app.auth import Role, build_otpauth_uri, get_current_role, get_totp_secret, require_roles
from app.conversation import ConversationStore, get_conversation_store
from app.client_service import (
    ClientIdentityConflictError,
    MissingClientDetailsError,
    resolve_or_create_client,
)
from app.database import Client, Product, SessionLocal, get_db, init_db
from app.dialogue import handle_turn
from app.history_service import client_orders
from app.inventory_service import (
    DuplicateProductError,
    create_product,
    list_products,
    seed_products,
)
from app.schemas import (
    ClientRecord,
    ClientResolutionRequest,
    ClientResolutionResponse,
    CommandResponse,
    NaturalLanguagePrompt,
    OrderRecord,
    ProductCreate,
    ProductRecord,
)

app = FastAPI(title="LanguageCRM API")

# Allow the TypeScript frontend to communicate with the backend
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup() -> None:
    init_db()
    with SessionLocal() as db:
        # A fresh database gets the demo catalog so the chatbot has stock to work with.
        if db.query(Product).first() is None:
            seed_products(db)
    print(
        "\n[RBAC] Copy a setup key into your authenticator app (Google Authenticator / Authy):\n"
        f"  operator -> secret: {get_totp_secret('operator')} | uri: {build_otpauth_uri('operator')}\n"
        f"  manager  -> secret: {get_totp_secret('manager')} | uri: {build_otpauth_uri('manager')}\n"
    )


@app.get("/health")
def health_check() -> dict[str, str]:
    return {"status": "ok", "service": "LanguageCRM Backend"}


@app.post("/api/clients/resolve", response_model=ClientResolutionResponse)
def resolve_client(
    data: ClientResolutionRequest,
    db: Session = Depends(get_db),
    _: Role = Depends(require_roles("operator", "manager")),
) -> ClientResolutionResponse:
    try:
        result = resolve_or_create_client(db, data.name, data.phone, data.email)
    except ClientIdentityConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except MissingClientDetailsError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if result is None:
        raise HTTPException(
            status_code=404, detail="No client matches the supplied phone number or email"
        )

    client, created = result
    return ClientResolutionResponse(
        **ClientRecord.model_validate(client).model_dump(), created=created
    )


@app.get("/api/clients", response_model=list[ClientRecord])
def list_clients(
    db: Session = Depends(get_db),
    _: Role = Depends(require_roles("operator", "manager")),
) -> list[ClientRecord]:
    """List stored clients, newest first (used by the dashboard, US-07)."""
    clients = db.query(Client).order_by(Client.id.desc()).all()
    return [ClientRecord.model_validate(client) for client in clients]


@app.get("/api/clients/{client_id}/orders", response_model=list[OrderRecord])
def get_client_orders(
    client_id: int,
    db: Session = Depends(get_db),
    _: Role = Depends(require_roles("operator", "manager")),
) -> list[OrderRecord]:
    """Return a client's orders, newest first (US-15); 404 if the client does not exist."""
    client = db.get(Client, client_id)
    if client is None:
        raise HTTPException(status_code=404, detail="Client not found")
    return [
        OrderRecord.model_validate(order).model_copy(update={"client_name": client.name})
        for order in client_orders(db, client_id)
    ]


@app.post("/api/products", response_model=ProductRecord, status_code=201)
def add_product(
    data: ProductCreate,
    db: Session = Depends(get_db),
    _: Role = Depends(require_roles("manager")),
) -> ProductRecord:
    """Add a new product with its initial stock (US-08) and category (US-13)."""
    try:
        product = create_product(
            db, data.name, data.price, data.stock_quantity, data.category
        )
    except DuplicateProductError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return ProductRecord.model_validate(product)


@app.get("/api/products", response_model=list[ProductRecord])
def get_products(db: Session = Depends(get_db)) -> list[ProductRecord]:
    """List products with their current stock, ordered by name."""
    return [ProductRecord.model_validate(product) for product in list_products(db)]


@app.post("/api/command", response_model=CommandResponse)
def process_command(
    data: NaturalLanguagePrompt,
    store: ConversationStore = Depends(get_conversation_store),
    db: Session = Depends(get_db),
    role: Role = Depends(get_current_role),
) -> CommandResponse:
    return handle_turn(data.prompt, data.locale, data.conversation_id, store, db, role=role)
