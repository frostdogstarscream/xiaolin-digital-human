-- A chunk already has the version FK. Authorize it directly from published
-- document membership instead of expanding the entire published chunk set twice.
ALTER POLICY read_chunks ON ak.chunk USING (
 tenant=(SELECT ak.ctx('tenant')) AND
 (base,document,version) IN (SELECT base,document,version FROM ak.release_entry)
);
ALTER POLICY read_vectors ON ak.embedding USING (
 tenant=(SELECT ak.ctx('tenant')) AND (base,chunk,profile) IN (SELECT * FROM ak.active_chunks())
);
CREATE INDEX entry_version_lookup ON ak.release_entry(tenant,base,document,version,release);

-- Runtime catalog uses RLS and is evaluated inside the current transaction.
CREATE FUNCTION ak.catalog() RETURNS TABLE(
 base text, release text, chunk_count bigint, profile text, model text, revision text,
 dimensions integer, normalization text, preprocessing text, query_instruction text
) LANGUAGE sql STABLE SECURITY INVOKER AS $$
 SELECT r.base,r.release,r.chunk_count,p.profile,p.model,p.revision,p.dimensions,
 p.normalization,p.preprocessing,p.query_instruction
 FROM ak.release r JOIN ak.profile p USING(tenant,profile)
 ORDER BY r.base
$$;
REVOKE EXECUTE ON FUNCTION ak.catalog() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ak.catalog() TO m2_app;
