-- Runs once, when the Postgres volume is first created.
CREATE DATABASE twiggy_test OWNER twiggy;
\connect twiggy
CREATE EXTENSION IF NOT EXISTS pg_trgm;
\connect twiggy_test
CREATE EXTENSION IF NOT EXISTS pg_trgm;
