-- yard-twin SQLite schema (PostGIS-ready: geometry is WKT in EPSG:4326; swap TEXT for geometry(…,4326))
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS slots (
    slot_id            TEXT PRIMARY KEY,
    zone_id            TEXT NOT NULL,
    slot_type          TEXT NOT NULL CHECK (slot_type IN ('SUV','SEDAN','HATCHBACK')),
    geom               TEXT NOT NULL,             -- WKT polygon, EPSG:4326
    centroid_lat       REAL NOT NULL,
    centroid_lon       REAL NOT NULL,
    dist_to_obl_m      REAL,
    status             TEXT NOT NULL DEFAULT 'FREE' CHECK (status IN ('FREE','RESERVED','OCCUPIED','BLOCKED')),
    confidence_status  TEXT NOT NULL DEFAULT 'unverified'
                       CHECK (confidence_status IN ('confirmed','probable','unverified','manual'))
);
CREATE INDEX IF NOT EXISTS ix_slots_type_status ON slots (slot_type, status);
CREATE INDEX IF NOT EXISTS ix_slots_zone ON slots (zone_id);

CREATE TABLE IF NOT EXISTS vehicles (
    vin            TEXT PRIMARY KEY CHECK (length(vin) = 17),
    model          TEXT NOT NULL,
    variant        TEXT NOT NULL,
    colour         TEXT NOT NULL,
    body_type      TEXT NOT NULL CHECK (body_type IN ('SUV','SEDAN','HATCHBACK')),
    production_ts  TEXT,
    vds_entry_ts   TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('ARRIVED','ASSIGNED','PARKED','PICKED','LOADED','SHIPPED')),
    slot_id        TEXT REFERENCES slots (slot_id),
    roof_colour    TEXT              -- dual-tone roof name (data/colours.csv); NULL = single-tone or not confirmed
);
CREATE INDEX IF NOT EXISTS ix_vehicles_pick ON vehicles (model, variant, colour, status, vds_entry_ts);
CREATE INDEX IF NOT EXISTS ix_vehicles_slot ON vehicles (slot_id);

CREATE TABLE IF NOT EXISTS model_demand (
    model               TEXT NOT NULL,
    variant             TEXT NOT NULL,
    avg_daily_dispatch  REAL NOT NULL,
    frequency_rank      INTEGER NOT NULL,
    PRIMARY KEY (model, variant)
);

CREATE TABLE IF NOT EXISTS trucks (
    truck_id          TEXT PRIMARY KEY,
    carrier           TEXT,
    capacity          INTEGER NOT NULL,
    truck_in_ts       TEXT,
    bay_id            TEXT,
    loading_start_ts  TEXT,
    loading_end_ts    TEXT,
    truck_out_ts      TEXT
);

CREATE TABLE IF NOT EXISTS orders (
    order_id  TEXT NOT NULL,
    truck_id  TEXT NOT NULL REFERENCES trucks (truck_id),
    dealer    TEXT NOT NULL,
    line_no   INTEGER NOT NULL,
    model     TEXT NOT NULL,
    variant   TEXT NOT NULL,
    colour    TEXT NOT NULL,
    qty       INTEGER NOT NULL CHECK (qty > 0),
    load_seq  INTEGER,                       -- optional: loading order on the carrier (1 = first on)
    PRIMARY KEY (order_id, line_no)
);
CREATE INDEX IF NOT EXISTS ix_orders_truck ON orders (truck_id);

CREATE TABLE IF NOT EXISTS assignments (
    truck_id   TEXT NOT NULL REFERENCES trucks (truck_id),
    vin        TEXT NOT NULL REFERENCES vehicles (vin),
    slot_id    TEXT,
    pick_seq   INTEGER NOT NULL,
    driver_id  TEXT,
    PRIMARY KEY (truck_id, vin)
);

CREATE TABLE IF NOT EXISTS events (
    event_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ts            TEXT NOT NULL,
    source        TEXT NOT NULL CHECK (source IN ('SCAN','RFID','UWB','GPS','CAMERA','SIM')),
    vin           TEXT,
    slot_id       TEXT,
    lat           REAL,
    lon           REAL,
    event_type    TEXT NOT NULL CHECK (event_type IN ('VDS_ENTRY','SLOT_ASSIGNED','PARKED','MOVE','PICKED','LOADED',
                                                      'TRUCK_IN','TRUCK_OUT','ALERT')),
    payload_json  TEXT
);
CREATE INDEX IF NOT EXISTS ix_events_ts ON events (ts);
CREATE INDEX IF NOT EXISTS ix_events_vin ON events (vin);
