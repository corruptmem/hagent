-- Count deliveries independently of the lifetime of rooms and inbox items.
CREATE TABLE room_news_rate (
    sender TEXT NOT NULL,
    recipient TEXT NOT NULL,
    at TEXT NOT NULL
) STRICT;
CREATE INDEX room_news_pair ON room_news_rate(sender, recipient, at);
CREATE INDEX room_news_age ON room_news_rate(at);
