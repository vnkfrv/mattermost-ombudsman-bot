-- Этап 1, закрытие проверок 08: участники и эпизоды (03 §4), версии сообщений (13 §4.4),
-- язык сотрудника (решение 3.19), история состава файлов (решение 3.17).

-- Текст на языке сотрудника; пусто — показывается русский.
ALTER TABLE problems ADD COLUMN title_user TEXT NOT NULL DEFAULT '';
ALTER TABLE problems ADD COLUMN restatement_user TEXT NOT NULL DEFAULT '';
ALTER TABLE problems ADD COLUMN summary_user TEXT NOT NULL DEFAULT '';
-- Суть для получателя, от третьего лица: «Со слов сотрудника…» (решение 3.6).
ALTER TABLE problems ADD COLUMN summary_official TEXT NOT NULL DEFAULT '';
ALTER TABLE problem_quotes ADD COLUMN translation TEXT NOT NULL DEFAULT '';

CREATE TABLE persons (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    problem_id         UUID NOT NULL REFERENCES problems(id),
    key                TEXT NOT NULL,
    label              TEXT NOT NULL,
    full_name          TEXT NOT NULL DEFAULT '',
    role               TEXT NOT NULL DEFAULT '',
    source_message_id  UUID REFERENCES messages(id),
    UNIQUE (problem_id, key)
);

CREATE TABLE episodes (
    id                 UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    problem_id         UUID NOT NULL REFERENCES problems(id),
    key                TEXT NOT NULL,
    label              TEXT NOT NULL,
    source_message_id  UUID REFERENCES messages(id),
    UNIQUE (problem_id, key)
);

-- scope_key: пусто — вся проблема, e1 — эпизод, a1 — участник.
ALTER TABLE question_instances ADD COLUMN person_id UUID REFERENCES persons(id);
ALTER TABLE question_instances ADD COLUMN episode_id UUID REFERENCES episodes(id);
ALTER TABLE question_instances ADD COLUMN scope_key TEXT NOT NULL DEFAULT '';
ALTER TABLE question_instances ADD COLUMN prompt_user TEXT NOT NULL DEFAULT '';
ALTER TABLE question_instances ADD COLUMN options_user TEXT[] NOT NULL DEFAULT '{}';
ALTER TABLE question_instances ADD COLUMN source_quote TEXT NOT NULL DEFAULT '';
ALTER TABLE question_instances ADD COLUMN normalized JSONB;
CREATE UNIQUE INDEX question_instances_scope ON question_instances(problem_id, position, scope_key) WHERE origin = 'base';

-- Правка и удаление поста — новая строка с previous_id, прежняя версия остаётся в архиве.
ALTER TABLE messages ADD COLUMN previous_id UUID REFERENCES messages(id);
ALTER TABLE messages ADD COLUMN event TEXT NOT NULL DEFAULT 'posted' CHECK (event IN ('posted', 'edited', 'deleted', 'gap'));
ALTER TABLE messages ADD COLUMN observed_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE messages ADD COLUMN superseded_at TIMESTAMPTZ;
DROP INDEX messages_post;
CREATE UNIQUE INDEX messages_post ON messages(mm_post_id, direction) WHERE mm_post_id IS NOT NULL AND previous_id IS NULL;

ALTER TABLE file_scopes ADD COLUMN added_at TIMESTAMPTZ NOT NULL DEFAULT now();
ALTER TABLE file_scopes ADD COLUMN removed_at TIMESTAMPTZ;

-- Событие взято в обработку и ещё не сохранено: после перезапуска бот возвращает кнопки и дочитывает сообщения.
ALTER TABLE sessions ADD COLUMN busy_since TIMESTAMPTZ;
