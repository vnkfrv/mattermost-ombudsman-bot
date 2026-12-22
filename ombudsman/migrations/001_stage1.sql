-- Этап 1: приём обращения до регистрации (V3/13_База_данных.md, разделы 4.1–4.4, 5).
-- Таблицы следующих этапов (админ-канал, согласования, доставка в каналы) добавят свои миграции.

CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE users (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    mm_user_id    TEXT NOT NULL UNIQUE,
    username      TEXT NOT NULL DEFAULT '',
    display_name  TEXT NOT NULL DEFAULT '',
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    disabled_at   TIMESTAMPTZ
);

CREATE TABLE settings (
    key         TEXT PRIMARY KEY,
    value       JSONB,
    changed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Тексты бота загружаются из V3/17_Тексты.md при каждом старте.
CREATE TABLE texts (
    key        TEXT PRIMARY KEY,
    text       TEXT NOT NULL,
    buttons    TEXT NOT NULL DEFAULT '',
    loaded_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Каталог (шаблон 14). Каждая загрузка — версия со снимком; оформление работает по снимку.
CREATE TABLE departments (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    key           TEXT NOT NULL UNIQUE,
    name          TEXT NOT NULL,
    connected_at  TIMESTAMPTZ,
    archived_at   TIMESTAMPTZ
);

CREATE TABLE category_groups (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    external_id  TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    archived_at  TIMESTAMPTZ
);

CREATE TABLE categories (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    external_id            TEXT NOT NULL UNIQUE,
    code                   TEXT NOT NULL UNIQUE,
    group_id               UUID NOT NULL REFERENCES category_groups(id),
    name                   TEXT NOT NULL,
    kind                   TEXT NOT NULL CHECK (kind IN ('complaint', 'thanks', 'suggestion', 'question')),
    priority               TEXT NOT NULL CHECK (priority IN ('P0', 'P1', 'P2', 'P3')),
    check_emergency        BOOLEAN NOT NULL DEFAULT FALSE,
    department_id          UUID REFERENCES departments(id),
    requires_confirmation  BOOLEAN NOT NULL DEFAULT TRUE,
    indicators             TEXT NOT NULL DEFAULT '',
    exclusions             TEXT NOT NULL DEFAULT '',
    archived_at            TIMESTAMPTZ
);

CREATE TABLE category_keywords (
    category_id         UUID NOT NULL REFERENCES categories(id),
    keyword             TEXT NOT NULL,
    normalized_keyword  TEXT NOT NULL,
    PRIMARY KEY (category_id, normalized_keyword)
);

CREATE TABLE questions (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    external_id     TEXT NOT NULL UNIQUE,
    text            TEXT NOT NULL,
    answer_format   TEXT NOT NULL,
    answer_options  TEXT[] NOT NULL DEFAULT '{}',
    semantic_role   TEXT NOT NULL DEFAULT 'Прочее',
    allow_unknown   BOOLEAN NOT NULL DEFAULT TRUE,
    archived_at     TIMESTAMPTZ
);

CREATE TABLE category_question_links (
    category_id     UUID NOT NULL REFERENCES categories(id),
    question_id     UUID NOT NULL REFERENCES questions(id),
    position        INTEGER NOT NULL CHECK (position > 0),
    condition_code  TEXT NOT NULL DEFAULT 'always',
    PRIMARY KEY (category_id, question_id),
    UNIQUE (category_id, position)
);

CREATE TABLE regulations (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    external_id    TEXT NOT NULL UNIQUE,
    topic          TEXT NOT NULL,
    keywords       TEXT NOT NULL DEFAULT '',
    answer_text    TEXT NOT NULL,
    link           TEXT NOT NULL DEFAULT '',
    department_id  UUID REFERENCES departments(id),
    approved_at    TEXT NOT NULL DEFAULT '',
    archived_at    TIMESTAMPTZ
);

CREATE TABLE catalog_versions (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source_hash  TEXT NOT NULL,
    source_name  TEXT NOT NULL DEFAULT '',
    snapshot     JSONB NOT NULL,
    loaded_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Сессия оформления: состояние сценария и защита от старых кнопок.
CREATE TABLE sessions (
    id                  UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id             UUID NOT NULL REFERENCES users(id),
    dm_channel_id       TEXT NOT NULL,
    state               TEXT NOT NULL,
    state_version       INTEGER NOT NULL DEFAULT 1,
    entry_mode          TEXT NOT NULL DEFAULT 'ordinary',
    data                JSONB NOT NULL DEFAULT '{}',
    word_count          INTEGER NOT NULL DEFAULT 0,
    threshold           INTEGER NOT NULL DEFAULT 50,
    round_no            INTEGER NOT NULL DEFAULT 0,
    language            TEXT NOT NULL DEFAULT 'ru',
    catalog_version_id  UUID REFERENCES catalog_versions(id),
    last_activity_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    warnings_sent       INTEGER NOT NULL DEFAULT 0,
    abandoned_at        TIMESTAMPTZ,
    closed_at           TIMESTAMPTZ,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX sessions_one_active ON sessions(user_id) WHERE closed_at IS NULL;

CREATE SEQUENCE appeal_number_seq START 1;

CREATE TABLE appeals (
    id                     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id             UUID NOT NULL UNIQUE REFERENCES sessions(id),
    user_id                UUID NOT NULL REFERENCES users(id),
    public_sequence        BIGINT UNIQUE,
    routing_mode_snapshot  TEXT NOT NULL DEFAULT 'hub_only',
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now(),
    registered_at          TIMESTAMPTZ
);
CREATE INDEX appeals_user_registered ON appeals(user_id, registered_at DESC);
CREATE INDEX appeals_registered ON appeals(registered_at);

CREATE TABLE applicant_profiles (
    appeal_id           UUID PRIMARY KEY REFERENCES appeals(id),
    full_name           TEXT NOT NULL DEFAULT '',
    job_title           TEXT NOT NULL DEFAULT '',
    workplace           TEXT NOT NULL DEFAULT '',
    unit_format         TEXT NOT NULL DEFAULT '',
    phone               TEXT NOT NULL DEFAULT '',
    field_sources       JSONB NOT NULL DEFAULT '{}',
    inaccuracy_comment  TEXT NOT NULL DEFAULT '',
    confirmed_at        TIMESTAMPTZ
);

CREATE TABLE problems (
    id                       UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    appeal_id                UUID NOT NULL REFERENCES appeals(id),
    temp_id                  TEXT NOT NULL,
    title                    TEXT NOT NULL DEFAULT '',
    restatement              TEXT NOT NULL DEFAULT '',
    kind                     TEXT NOT NULL DEFAULT 'complaint',
    category_id              UUID REFERENCES categories(id),
    department_id            UUID REFERENCES departments(id),
    classifier_snapshot      JSONB,
    summary_text             TEXT NOT NULL DEFAULT '',
    base_priority            TEXT NOT NULL DEFAULT 'P2',
    current_priority         TEXT NOT NULL DEFAULT 'P2',
    current_danger           BOOLEAN NOT NULL DEFAULT FALSE,
    emergency_registered_at  TIMESTAMPTZ,
    status                   TEXT NOT NULL DEFAULT 'draft',
    position                 INTEGER NOT NULL DEFAULT 0,
    final_order              INTEGER,
    closed_reason            TEXT,
    needs_manual_review      BOOLEAN NOT NULL DEFAULT FALSE,
    manual_reason            TEXT NOT NULL DEFAULT '',
    regulation_id            UUID REFERENCES regulations(id),
    confirmed_at             TIMESTAMPTZ,
    created_at               TIMESTAMPTZ NOT NULL DEFAULT now(),
    state_version            INTEGER NOT NULL DEFAULT 1,
    UNIQUE (appeal_id, temp_id)
);
CREATE UNIQUE INDEX problems_final_order ON problems(appeal_id, final_order) WHERE final_order IS NOT NULL;

CREATE TABLE classifications (
    problem_id   UUID NOT NULL REFERENCES problems(id),
    revision     INTEGER NOT NULL,
    category_id  UUID REFERENCES categories(id),
    assigned_by  TEXT NOT NULL,
    reason       TEXT NOT NULL DEFAULT '',
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (problem_id, revision)
);

CREATE TABLE messages (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    appeal_id      UUID REFERENCES appeals(id),
    session_id     UUID NOT NULL REFERENCES sessions(id),
    mm_post_id     TEXT,
    direction      TEXT NOT NULL CHECK (direction IN ('in', 'out')),
    text           TEXT NOT NULL DEFAULT '',
    file_ids       JSONB NOT NULL DEFAULT '[]',
    voice_file_id  TEXT,
    text_source    TEXT NOT NULL DEFAULT 'typed',
    purpose        TEXT NOT NULL DEFAULT '',
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX messages_post ON messages(mm_post_id, direction) WHERE mm_post_id IS NOT NULL;
CREATE INDEX messages_session ON messages(session_id, created_at);

CREATE TABLE problem_messages (
    problem_id       UUID NOT NULL REFERENCES problems(id),
    message_id       UUID NOT NULL REFERENCES messages(id),
    allowed_excerpt  TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (problem_id, message_id)
);

CREATE TABLE problem_quotes (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    problem_id   UUID NOT NULL REFERENCES problems(id),
    message_id   UUID NOT NULL REFERENCES messages(id),
    start_offset INTEGER NOT NULL,
    end_offset   INTEGER NOT NULL,
    text         TEXT NOT NULL,
    verified_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Вопрос в конкретной проблеме: из каталога (origin=base) или уточнение ИИ (origin=ai).
CREATE TABLE question_instances (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    problem_id       UUID NOT NULL REFERENCES problems(id),
    question_ext_id  TEXT,
    origin           TEXT NOT NULL CHECK (origin IN ('base', 'ai')),
    prompt_snapshot  TEXT NOT NULL,
    answer_format    TEXT NOT NULL DEFAULT 'Текст',
    semantic_role    TEXT NOT NULL DEFAULT 'Прочее',
    allow_unknown    BOOLEAN NOT NULL DEFAULT TRUE,
    answer_options   TEXT[] NOT NULL DEFAULT '{}',
    condition_code   TEXT NOT NULL DEFAULT 'always',
    position         INTEGER NOT NULL,
    round_no         INTEGER NOT NULL DEFAULT 0,
    state            TEXT NOT NULL DEFAULT 'missing'
                     CHECK (state IN ('missing', 'asked', 'answered', 'unknown', 'refused', 'not_applicable')),
    value            TEXT NOT NULL DEFAULT '',
    source           TEXT NOT NULL DEFAULT '',
    source_message_id UUID REFERENCES messages(id),
    shared_group     TEXT,
    reason           TEXT NOT NULL DEFAULT '',
    asked_at         TIMESTAMPTZ,
    answered_at      TIMESTAMPTZ
);
CREATE INDEX question_instances_problem ON question_instances(problem_id, origin, position);

CREATE TABLE answer_versions (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    instance_id  UUID NOT NULL REFERENCES question_instances(id),
    state        TEXT NOT NULL,
    value        TEXT NOT NULL,
    source       TEXT NOT NULL,
    message_id   UUID REFERENCES messages(id),
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE summary_versions (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    problem_id    UUID NOT NULL REFERENCES problems(id),
    revision      INTEGER NOT NULL,
    text          TEXT NOT NULL,
    quotes        JSONB NOT NULL DEFAULT '[]',
    confirmed_at  TIMESTAMPTZ,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (problem_id, revision)
);

CREATE TABLE files (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id  UUID NOT NULL REFERENCES sessions(id),
    appeal_id   UUID REFERENCES appeals(id),
    mm_file_id  TEXT NOT NULL,
    name        TEXT NOT NULL DEFAULT '',
    mime        TEXT NOT NULL DEFAULT '',
    size        BIGINT NOT NULL DEFAULT 0,
    message_id  UUID REFERENCES messages(id),
    scope       TEXT NOT NULL DEFAULT 'pending' CHECK (scope IN ('pending', 'problem', 'common', 'excluded')),
    removed_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, mm_file_id)
);

CREATE TABLE file_scopes (
    file_id     UUID NOT NULL REFERENCES files(id),
    problem_id  UUID NOT NULL REFERENCES problems(id),
    PRIMARY KEY (file_id, problem_id)
);

-- Чат с MagnitGPT: одно обращение — один чат (решение 3.2, раздел «Корпоративный ИИ-шлюз» в 07).
CREATE TABLE ai_conversations (
    id                        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id                UUID NOT NULL UNIQUE REFERENCES sessions(id),
    model                     TEXT NOT NULL,
    compacted_until_position  INTEGER NOT NULL DEFAULT 0,
    created_at                TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE ai_messages (
    conversation_id  UUID NOT NULL REFERENCES ai_conversations(id),
    position         INTEGER NOT NULL,
    role             TEXT NOT NULL CHECK (role IN ('system', 'user', 'assistant')),
    content          TEXT NOT NULL,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (conversation_id, position)
);

CREATE TABLE ai_runs (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id  UUID NOT NULL REFERENCES ai_conversations(id),
    stage            TEXT NOT NULL,
    outcome          TEXT NOT NULL,
    result           JSONB,
    error            TEXT NOT NULL DEFAULT '',
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE timers (
    id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    kind        TEXT NOT NULL,
    session_id  UUID REFERENCES sessions(id),
    appeal_id   UUID REFERENCES appeals(id),
    due_at      TIMESTAMPTZ NOT NULL,
    state       TEXT NOT NULL DEFAULT 'pending' CHECK (state IN ('pending', 'done', 'cancelled')),
    dedup_key   TEXT NOT NULL UNIQUE,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX timers_due ON timers(due_at) WHERE state = 'pending';

-- Пакеты и очередь доставки. На этапе 1 задания только создаются, отправит их этап 3.
CREATE TABLE delivery_packages (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    appeal_id      UUID NOT NULL REFERENCES appeals(id),
    recipient_key  TEXT NOT NULL,
    kind           TEXT NOT NULL,
    content        JSONB NOT NULL,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE outbox (
    id               UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    package_id       UUID NOT NULL REFERENCES delivery_packages(id),
    state            TEXT NOT NULL DEFAULT 'queued',
    idempotency_key  TEXT NOT NULL UNIQUE,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE status_requests (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    problem_id    UUID NOT NULL REFERENCES problems(id),
    user_id       UUID NOT NULL REFERENCES users(id),
    requested_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE withdrawals (
    id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    appeal_id     UUID NOT NULL REFERENCES appeals(id),
    author_id     UUID NOT NULL REFERENCES users(id),
    confirmed_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE withdrawal_items (
    withdrawal_id  UUID NOT NULL REFERENCES withdrawals(id),
    problem_id     UUID NOT NULL REFERENCES problems(id),
    PRIMARY KEY (withdrawal_id, problem_id)
);
