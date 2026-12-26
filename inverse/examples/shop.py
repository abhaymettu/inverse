"""A reservation-backed shopping basket with a discontinuous shipping price."""


def seed(db):
    db.executescript("""
        CREATE TABLE products(sku TEXT PRIMARY KEY, cents INTEGER, lead_days INTEGER,
                              stock INTEGER NOT NULL CHECK(stock >= 0));
        CREATE TABLE basket(sku TEXT PRIMARY KEY REFERENCES products,
                            units INTEGER NOT NULL CHECK(units >= 0));
        CREATE TABLE delivery(service TEXT PRIMARY KEY, fee INTEGER, days INTEGER);
        CREATE TABLE checkout(service REFERENCES delivery);
        CREATE TABLE ledger(id INTEGER PRIMARY KEY, sku TEXT, delta INTEGER);
        CREATE TRIGGER reserve AFTER UPDATE OF units ON basket BEGIN
            UPDATE products SET stock=stock+OLD.units-NEW.units WHERE sku=NEW.sku;
            INSERT INTO ledger(sku,delta) VALUES (NEW.sku,NEW.units-OLD.units);
        END;
        INSERT INTO products VALUES ('lamp',4000,0,2), ('cable',600,0,5),
            ('clips',400,0,4), ('fuse',200,0,5), ('bracket',400,3,1), ('bulb',800,0,3);
        INSERT INTO basket SELECT sku,0 FROM products;
        UPDATE basket SET units=1 WHERE sku IN ('lamp','cable');
        INSERT INTO delivery VALUES ('ground',900,3), ('express',1800,1), ('pickup',0,0);
        INSERT INTO checkout VALUES ('ground');
    """)


def actions(db):
    for sku, units, available in db.execute("""
        SELECT sku,units,stock FROM basket JOIN products USING (sku) ORDER BY sku
    """):
        if available:
            yield {"op": "add", "sku": sku}
        if units:
            yield {"op": "remove", "sku": sku}
    for (service,) in db.execute(
        "SELECT service FROM delivery EXCEPT SELECT service FROM checkout"
    ):
        yield {"op": "ship", "service": service}


def apply(db, action):
    op = action["op"]
    if op == "ship":
        db.execute("UPDATE checkout SET service=:service", action)
    else:
        delta = {"add": 1, "remove": -1}[op]
        db.execute("UPDATE basket SET units=units+? WHERE sku=?", (delta, action["sku"]))


def observe(db):
    subtotal, wait = db.execute("""
        SELECT coalesce(sum(units*cents),0),coalesce(max(lead_days),0)
        FROM basket JOIN products USING(sku) WHERE units>0
    """).fetchone()
    service, fee, days = db.execute(
        "SELECT * FROM checkout JOIN delivery USING(service)"
    ).fetchone()
    if (service == "ground" and subtotal >= 5000) or not subtotal:
        fee = 0
    tax = (subtotal + 5) // 10
    return {
        "total_cents": subtotal + tax + fee,
        "subtotal_cents": subtotal,
        "tax_cents": tax,
        "shipping_cents": fee,
        "service": service,
        "days_to_arrival": wait + days,
        "available": dict(db.execute("SELECT sku,stock FROM products")),
        **{f"units.{sku}": n for sku, n in db.execute("SELECT sku,units FROM basket")},
    }
