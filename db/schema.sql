-- repro-agent storage. Bugs come in, the agent reproduces them, evidence and
-- the generated regression test are stored so a run is fully auditable.

create table if not exists bugs (
    id          bigserial primary key,
    created_at  timestamptz not null default now(),
    target_url  text not null,
    title       text not null,
    description text not null,          -- natural-language bug report
    status      text not null default 'open'  -- open | reproduced | not_reproduced
);

-- One reproduction attempt over a bug. model_version records which reasoning
-- model produced the run so results are attributable.
create table if not exists runs (
    id             bigserial primary key,
    bug_id         bigint not null references bugs(id),
    started_at     timestamptz not null default now(),
    finished_at    timestamptz,
    status         text not null default 'running', -- running | reproduced | not_reproduced | error
    model_version  text not null,
    reproduced     boolean,
    attempts       integer not null default 0,      -- how many times the failure was re-confirmed
    summary        text,
    error          text
);

-- The ordered structured actions the agent took (open_url, click, type, ...).
-- This is the "actions before code" record that the test generator turns into
-- a deterministic Playwright test.
create table if not exists actions (
    id          bigserial primary key,
    run_id      bigint not null references runs(id),
    seq         integer not null,
    tool        text not null,          -- open_url | click | type | ...
    args        jsonb not null,
    result      jsonb,                  -- structured result returned to the model
    ts          timestamptz not null default now()
);

create index if not exists idx_actions_run on actions (run_id, seq);

-- Evidence captured during a run: screenshots, console logs, network entries,
-- and the Playwright trace. Stored as a pointer to a file on disk plus a small
-- summary; the file lives under runs/<run_id>/.
create table if not exists evidence (
    id          bigserial primary key,
    run_id      bigint not null references runs(id),
    kind        text not null,          -- screenshot | console | network | trace | video | usage
    path        text,                   -- file path on disk
    detail      jsonb,                  -- e.g. the failing network entry
    ts          timestamptz not null default now()
);

create index if not exists idx_evidence_run on evidence (run_id);

-- A generated regression test tied to a verified reproduction.
create table if not exists tests (
    id          bigserial primary key,
    run_id      bigint not null references runs(id),
    created_at  timestamptz not null default now(),
    framework   text not null default 'playwright-pytest',
    path        text not null,          -- generated test file on disk
    source      text not null           -- the test source, also stored inline
);

-- Records of running a generated test (e.g. before/after a fix).
create table if not exists executions (
    id          bigserial primary key,
    test_id     bigint not null references tests(id),
    ran_at      timestamptz not null default now(),
    passed      boolean not null,
    output      text
);
