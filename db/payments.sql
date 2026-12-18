-- P12c: the card company's database - another company's system, standing in for the one that holds
-- the guests' money. PostgreSQL runs this file once, when the payments database is first created.

-- What each guest has, and whether the card still works.
CREATE TABLE accounts (
    guest_email text PRIMARY KEY,
    balance     numeric(10,2) NOT NULL CHECK (balance >= 0),
    closed      boolean NOT NULL DEFAULT false
);

-- P12c: one row per request id the hotel sent. The card company writes down what it decided for an
-- id in the same transaction as the money, so the same call asked again is answered from here.
CREATE TABLE charges (
    request_id     text PRIMARY KEY,
    reservation_id text NOT NULL,
    guest_email    text NOT NULL,
    kind           text NOT NULL CHECK (kind IN ('charge', 'declined', 'refund', 'void')),
    amount         numeric(10,2) NOT NULL CHECK (amount >= 0)
);

INSERT INTO accounts (guest_email, balance) VALUES
    ('maya@example.com', 500),
    ('omar@example.com', 500),
    ('nora@example.com', 500),
    ('ali@example.com',  100);

-- P10's tools/burst books as guest1R7@example.com ... guest15R8@example.com. They get accounts too,
-- so it still books.
INSERT INTO accounts (guest_email, balance)
SELECT format('guest%s%s@example.com', night, room), 5000
FROM generate_series(1, 15) AS night, unnest(ARRAY['R7', 'R8']) AS room;
