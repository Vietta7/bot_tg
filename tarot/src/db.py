import json
import os
from urllib.parse import urlparse

import psycopg
from psycopg.rows import dict_row

DATABASE_URL = os.getenv("DATABASE_URL")

MIGRATION_SQL = """
create extension if not exists pgcrypto;

create table if not exists users (
    id bigserial primary key,
    telegram_user_id bigint not null unique,
    username text,
    first_name text,
    source text,
    created_at timestamptz not null default now()
);

create table if not exists products (
    id text primary key,
    title text not null,
    description text not null,
    price_stars integer not null check (price_stars > 0),
    active boolean not null default true,
    created_at timestamptz not null default now()
);

create table if not exists orders (
    id uuid primary key default gen_random_uuid(),
    telegram_user_id bigint not null,
    product_id text not null references products(id),
    status text not null check (status in ('pending', 'paid', 'delivered', 'failed')),
    payload text not null unique,
    telegram_payment_charge_id text unique,
    total_amount integer not null,
    currency text not null,
    source text,
    spread_id uuid,
    created_at timestamptz not null default now(),
    updated_at timestamptz not null default now()
);

create table if not exists spreads (
    id uuid primary key default gen_random_uuid(),
    telegram_user_id bigint not null,
    order_payload text not null unique,
    spread_type text not null,
    cards jsonb not null,
    interpretation text not null,
    created_at timestamptz not null default now()
);

insert into products (id, title, description, price_stars)
values
    ('one_question', 'Один вопрос', 'Быстрый расклад по одному вопросу', 25),
    ('relationship', 'Отношения', 'Расклад на отношения и динамику пары', 25),
    ('career', 'Работа и деньги', 'Расклад на карьеру, деньги и ближайший период', 25),
    ('present', 'Настоящее', 'Расклад на текущий момент и внутреннее состояние', 25),
    ('future', 'Будущее', 'Расклад на ближайший вектор будущего', 25)
on conflict (id) do update
set
    title = excluded.title,
    description = excluded.description,
    price_stars = excluded.price_stars,
    active = true;

update products
set active = false
where id = 'week_ahead';
"""


def masked_db_url() -> str:
    if not DATABASE_URL:
        return "DATABASE_URL is not set"

    p = urlparse(DATABASE_URL)
    host = p.hostname or "unknown"
    db = (p.path or "/").lstrip("/") or "unknown"
    user = p.username or "unknown"
    return f"postgresql://{user}:***@{host}/{db}"


def conn():
    if not DATABASE_URL:
        raise RuntimeError("DATABASE_URL is not set")
    return psycopg.connect(DATABASE_URL, row_factory=dict_row)


def migrate():
    with conn() as c:
        with c.cursor() as cur:
            cur.execute(MIGRATION_SQL)
        c.commit()


def upsert_user(telegram_user_id: int, username: str | None, first_name: str | None, source: str):
    with conn() as c:
        with c.cursor() as cur:
            cur.execute(
                """
                insert into users (telegram_user_id, username, first_name, source)
                values (%s, %s, %s, %s)
                on conflict (telegram_user_id)
                do update set
                    username = excluded.username,
                    first_name = excluded.first_name,
                    source = excluded.source
                """,
                (telegram_user_id, username, first_name, source),
            )
        c.commit()


def list_products() -> list[dict]:
    with conn() as c:
        with c.cursor() as cur:
            cur.execute(
                """
                select id, title, description, price_stars
                from products
                where active = true
                order by title
                """
            )
            return cur.fetchall()


def get_product(product_id: str) -> dict | None:
    with conn() as c:
        with c.cursor() as cur:
            cur.execute(
                """
                select id, title, description, price_stars, active
                from products
                where id = %s
                """,
                (product_id,),
            )
            return cur.fetchone()


def create_pending_order(
    telegram_user_id: int,
    product_id: str,
    payload: str,
    total_amount: int,
    currency: str,
    source: str,
):
    with conn() as c:
        with c.cursor() as cur:
            cur.execute(
                """
                insert into orders (
                    telegram_user_id,
                    product_id,
                    status,
                    payload,
                    total_amount,
                    currency,
                    source
                )
                values (%s, %s, 'pending', %s, %s, %s, %s)
                on conflict (payload) do nothing
                """,
                (telegram_user_id, product_id, payload, total_amount, currency, source),
            )
        c.commit()


def mark_order_paid(
    payload: str,
    telegram_user_id: int,
    charge_id: str,
    total_amount: int,
    currency: str,
):
    with conn() as c:
        with c.cursor() as cur:
            cur.execute(
                """
                update orders
                set
                    status = 'paid',
                    telegram_payment_charge_id = %s,
                    total_amount = %s,
                    currency = %s,
                    updated_at = now()
                where payload = %s and telegram_user_id = %s
                returning product_id
                """,
                (charge_id, total_amount, currency, payload, telegram_user_id),
            )
            row = cur.fetchone()
        c.commit()
        return row


def save_spread(
    telegram_user_id: int,
    payload: str,
    spread_type: str,
    cards: list[str],
    interpretation: str,
):
    with conn() as c:
        with c.cursor() as cur:
            cur.execute(
                """
                insert into spreads (
                    telegram_user_id,
                    order_payload,
                    spread_type,
                    cards,
                    interpretation
                )
                values (%s, %s, %s, %s::jsonb, %s)
                on conflict (order_payload) do nothing
                """,
                (
                    telegram_user_id,
                    payload,
                    spread_type,
                    json.dumps(cards, ensure_ascii=False),
                    interpretation,
                ),
            )

            cur.execute(
                """
                update orders
                set status = 'delivered', updated_at = now()
                where payload = %s and telegram_user_id = %s
                """,
                (payload, telegram_user_id),
            )
        c.commit()
