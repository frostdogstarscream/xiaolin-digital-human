-- Additive, immutable search terms and release-bound curated questions.
CREATE TABLE ak.lexeme (
 tenant text, base text, chunk text, terms tsvector NOT NULL,
 PRIMARY KEY(tenant,base,chunk),
 FOREIGN KEY(tenant,base,chunk) REFERENCES ak.chunk
);
CREATE INDEX lexeme_terms ON ak.lexeme USING gin(terms);
CREATE TABLE ak.faq (
 tenant text, base text, release text, normalized text CHECK (normalized<>''),
 chunk text NOT NULL, answer text NOT NULL CHECK (answer<>''), approved boolean NOT NULL DEFAULT false,
 PRIMARY KEY(tenant,base,release,normalized),
 FOREIGN KEY(tenant,base,release) REFERENCES ak.release,
 FOREIGN KEY(tenant,base,chunk) REFERENCES ak.chunk
);
ALTER TABLE ak.lexeme ENABLE ROW LEVEL SECURITY;
ALTER TABLE ak.faq ENABLE ROW LEVEL SECURITY;
CREATE POLICY read_terms ON ak.lexeme FOR SELECT TO m2_app USING (
 tenant=ak.ctx('tenant') AND (base,chunk) IN (SELECT base,chunk FROM ak.chunk)
);
CREATE POLICY approved_faq ON ak.faq FOR SELECT TO m2_app USING (
 tenant=ak.ctx('tenant') AND approved AND (base,release) IN (SELECT base,release FROM ak.release)
 AND (base,chunk) IN (SELECT base,chunk FROM ak.chunk)
);
GRANT SELECT ON ak.lexeme,ak.faq TO m2_app;
