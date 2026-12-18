-- The hotel booking app's tables. PostgreSQL runs this file once, when the database is first created.
-- Rooms owns the rooms table and Reservations owns the reservations table, so there is no foreign key
-- between them: each module keeps its own data (L03).

-- P09 Step 7: the overlap rule, enforced by PostgreSQL itself.
-- btree_gist lets a GiST index hold plain equality (room WITH =) next to a range test
-- (daterange WITH &&). Without it PostgreSQL refuses the constraint: gist has no
-- equality operator class for text on its own.
CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE rooms (
    number     text PRIMARY KEY,
    type       text NOT NULL,
    -- P12c: the front desk's flag. A room out of service cannot be booked, and a booking of it that
    -- is already being made is let go when the saga asks before confirming.
    in_service boolean NOT NULL DEFAULT true
);

CREATE TABLE reservations (
    id          text PRIMARY KEY,          -- R101, R102 ...: a second R101 is refused
    guest_name  text NOT NULL,
    guest_email text NOT NULL,
    room        text NOT NULL,
    check_in    date NOT NULL,
    check_out   date NOT NULL,
    -- P12c: Pending is born first and holds the room while the saga takes the deposit.
    status      text NOT NULL CHECK (status IN ('Pending', 'Confirmed', 'Cancelled')),
    -- P12c Step 5: what the guest asked for, and one counter per machine that changed it.
    special_request text CHECK (char_length(special_request) BETWEEN 1 AND 200),
    version         jsonb NOT NULL DEFAULT '{}',
    CHECK (check_out > check_in),

    CONSTRAINT reservations_no_overlap EXCLUDE USING gist (
        room WITH =,
        daterange(check_in, check_out, '[)') WITH &&
    ) WHERE (status IN ('Pending', 'Confirmed'))   -- P12c: a held room counts too
);

-- P09 Step 1: reservation ids come from here, not from counting the rows.
-- nextval never returns the same number twice, even to two transactions running at the same moment.
CREATE SEQUENCE reservation_ids START 101;

-- P11 Step 2: one row per booking attempt a client has claimed.
-- key is the PRIMARY KEY, so a second request carrying it collides here rather than booking again.
CREATE TABLE idempotency_keys (
    key            text PRIMARY KEY,
    request_hash   text NOT NULL,
    reservation_id text,                                   -- R101, R102 ... once the booking is made
    created_at     timestamptz NOT NULL DEFAULT now()      -- keys are deleted after 24 hours
);

-- P12c Step 2: the outbox. A note is written in the booking's own transaction, so "an email is owed"
-- is exactly as durable as the booking. The relay publishes it, then marks it sent.
CREATE TABLE outbox (
    id             bigint GENERATED ALWAYS AS IDENTITY (START WITH 9001) PRIMARY KEY,
    event          text NOT NULL,
    reservation_id text NOT NULL,
    payload        jsonb NOT NULL,
    sent           boolean NOT NULL DEFAULT false,
    created_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE (reservation_id, event)
);

-- P12c Step 2: every note the email service has acted on. The note id decides, so a note delivered
-- twice is emailed once.
CREATE TABLE emails (
    note_id        bigint PRIMARY KEY,
    reservation_id text NOT NULL,
    sent_at        timestamptz NOT NULL DEFAULT now()
);

-- P12c Step 3: how far each booking's saga got. Written in the same hotel transaction as the step
-- itself, so the saga can always be carried on from here.
CREATE TABLE saga_runs (
    reservation_id text PRIMARY KEY,
    state          text NOT NULL CHECK (state IN ('room_reserved', 'charged', 'done',
                                                  'compensating', 'compensated', 'stuck')),
    guest_email    text NOT NULL,
    amount         numeric(10,2) NOT NULL,
    charge_request text NOT NULL,
    refund_request text,
    outcome        text CHECK (outcome IN ('Booked', 'DepositDeclined', 'RoomWithdrawn', 'DepositUnconfirmed')),
    note           text,
    updated_at     timestamptz NOT NULL DEFAULT now()
);

-- P12c Step 5: two edits of one special request that never saw each other. Both are kept, and the
-- front desk decides.
CREATE TABLE clashes (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    reservation_id text NOT NULL,
    kept_request   text,
    kept_version   jsonb NOT NULL,
    other_request  text,
    other_version  jsonb NOT NULL,
    noticed_at     timestamptz NOT NULL DEFAULT now(),
    UNIQUE NULLS NOT DISTINCT (reservation_id, other_version, other_request)
);

INSERT INTO rooms (number, type) VALUES ('R7', 'Standard'), ('R8', 'Deluxe');
