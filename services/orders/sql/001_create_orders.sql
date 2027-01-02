CREATE TABLE orders (
    id UUID PRIMARY KEY,
    sku TEXT NOT NULL CHECK (sku <> ''),
    quantity BIGINT NOT NULL CHECK (quantity > 0),
    status TEXT NOT NULL DEFAULT 'accepted' CHECK (status = 'accepted'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
