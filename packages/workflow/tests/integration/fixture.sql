-- PostgreSQL fixture for the public tables used by workflow tests.
-- Apply once to a fresh, disposable database. The dashboard owns migrations.
BEGIN;
DO $$
BEGIN
    IF right(current_database(), 5) <> '_test' THEN
        RAISE EXCEPTION 'Use a disposable database with a name ending in _test';
    END IF;
END $$;

CREATE TYPE "WorkflowStatus" AS ENUM ('DRAFT', 'ACTIVE', 'INACTIVE');
CREATE TYPE "NodeCategory" AS ENUM ('TRIGGER', 'ACTION', 'CONDITION', 'CONNECTOR');
CREATE TYPE "ErrorPolicy" AS ENUM ('FAIL', 'SKIP', 'RETRY');
CREATE TYPE "RunStatus" AS ENUM ('QUEUED', 'RUNNING', 'PAUSED', 'COMPLETED', 'FAILED');
CREATE TYPE "StepRunStatus" AS ENUM ('PENDING', 'RUNNING', 'COMPLETED', 'FAILED', 'SKIPPED');

CREATE TABLE "User" (
    id text PRIMARY KEY,
    email text UNIQUE NOT NULL,
    name text NOT NULL,
    "emailVerified" boolean NOT NULL,
    "createdAt" timestamp NOT NULL,
    "updatedAt" timestamp NOT NULL
);
CREATE TABLE "Workspace" (
    id text PRIMARY KEY,
    name text NOT NULL,
    "ownerId" text NOT NULL REFERENCES "User"(id),
    "createdAt" timestamp NOT NULL,
    "updatedAt" timestamp NOT NULL
);
CREATE TABLE "Workflows" (
    id text PRIMARY KEY,
    "workspaceId" text NOT NULL REFERENCES "Workspace"(id),
    name text NOT NULL,
    description text,
    status "WorkflowStatus" NOT NULL DEFAULT 'DRAFT',
    version integer NOT NULL DEFAULT 1,
    "createdAt" timestamp NOT NULL DEFAULT now(),
    "updatedAt" timestamp NOT NULL
);
CREATE TABLE "WorkflowNodes" (
    id text PRIMARY KEY,
    "workflowId" text NOT NULL REFERENCES "Workflows"(id) ON DELETE CASCADE,
    "nodeId" text NOT NULL,
    type text NOT NULL,
    category "NodeCategory" NOT NULL,
    label text NOT NULL,
    config jsonb NOT NULL,
    "inputParameters" jsonb NOT NULL,
    "outputParameters" jsonb NOT NULL,
    "positionX" double precision NOT NULL,
    "positionY" double precision NOT NULL,
    "errorPolicy" "ErrorPolicy" NOT NULL,
    "createdAt" timestamp NOT NULL DEFAULT now(),
    UNIQUE ("workflowId", "nodeId")
);
CREATE TABLE "WorkflowEdges" (
    id text PRIMARY KEY,
    "workflowId" text NOT NULL REFERENCES "Workflows"(id) ON DELETE CASCADE,
    "sourceNodeId" text NOT NULL,
    "targetNodeId" text NOT NULL,
    "sourceHandle" text,
    "createdAt" timestamp NOT NULL DEFAULT now()
);
CREATE TABLE "WorkflowRuns" (
    id text PRIMARY KEY,
    "workflowId" text NOT NULL REFERENCES "Workflows"(id) ON DELETE CASCADE,
    "triggerNodeId" text REFERENCES "WorkflowNodes"(id) ON DELETE SET NULL,
    status "RunStatus" NOT NULL DEFAULT 'QUEUED',
    "inputData" jsonb,
    "correlationId" text,
    "errorMessage" text,
    "createdAt" timestamp NOT NULL DEFAULT now(),
    "startedAt" timestamp,
    "completedAt" timestamp
);
CREATE TABLE "WorkflowNodeRuns" (
    id text PRIMARY KEY,
    "workflowRunId" text NOT NULL REFERENCES "WorkflowRuns"(id) ON DELETE CASCADE,
    "nodeId" text NOT NULL,
    status "StepRunStatus" NOT NULL DEFAULT 'PENDING',
    "inputData" jsonb,
    "outputData" jsonb,
    "errorMessage" text,
    "retryCount" integer NOT NULL DEFAULT 0,
    "startedAt" timestamp,
    "completedAt" timestamp
);
COMMIT;
