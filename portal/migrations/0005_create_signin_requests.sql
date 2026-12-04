-- A user who lost their sign-in link asks for a new one; the admin sees it and sends the link.
-- One pending request per user, cleared when the admin sends or rotates the link.
-- No foreign key: users are deactivated, not deleted, and the admin list joins to users anyway.
CREATE TABLE IF NOT EXISTS signin_requests (
  user_id      BIGINT PRIMARY KEY,
  requested_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
