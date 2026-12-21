-- Separate database for the integration test suite, so tests never wipe dev data.
-- Runs only on first container start (empty volume).
CREATE DATABASE banka_test;
