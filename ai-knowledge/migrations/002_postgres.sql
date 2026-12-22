-- Local M2 schema. Run atomically as m2_owner, after CREATE EXTENSION vector.
CREATE SCHEMA ak AUTHORIZATION m2_owner;
REVOKE ALL ON SCHEMA ak FROM PUBLIC;
GRANT USAGE ON SCHEMA ak TO m2_app,m2_editor;
ALTER DEFAULT PRIVILEGES REVOKE EXECUTE ON FUNCTIONS FROM PUBLIC;

CREATE TABLE ak.tenant (
 tenant text PRIMARY KEY CHECK(tenant<>''), active boolean NOT NULL DEFAULT true
);
CREATE TABLE ak.avatar (
 tenant text REFERENCES ak.tenant, avatar text CHECK(avatar<>''), active boolean NOT NULL DEFAULT true,
 PRIMARY KEY(tenant,avatar)
);
CREATE TABLE ak.subject (
 tenant text REFERENCES ak.tenant, actor text CHECK(actor<>''), scope text CHECK(scope<>''),
 identity_kind text NOT NULL CHECK(identity_kind IN ('visitor','verified','manager')),
 policy_version bigint NOT NULL DEFAULT 1 CHECK(policy_version>0),
 active boolean NOT NULL DEFAULT true, PRIMARY KEY(tenant,actor,scope)
);
CREATE TABLE ak.avatar_access (
 tenant text, avatar text, actor text, scope text, can_read_memory boolean NOT NULL DEFAULT false,
 can_write_memory boolean NOT NULL DEFAULT false,
 PRIMARY KEY(tenant,avatar,actor,scope),
 FOREIGN KEY(tenant,avatar) REFERENCES ak.avatar,
 FOREIGN KEY(tenant,actor,scope) REFERENCES ak.subject
);
CREATE TABLE ak.profile (
 tenant text REFERENCES ak.tenant, profile text CHECK(profile<>''), model text NOT NULL,
 revision text NOT NULL, dimensions int NOT NULL CHECK(dimensions BETWEEN 1 AND 16000),
 normalization text NOT NULL, preprocessing text NOT NULL, query_instruction text NOT NULL,
 PRIMARY KEY(tenant,profile), UNIQUE(tenant,profile,dimensions),
 UNIQUE(tenant,model,revision,dimensions,normalization,preprocessing,query_instruction)
);
CREATE TABLE ak.base (
 tenant text REFERENCES ak.tenant, base text CHECK(base<>''), enabled boolean NOT NULL DEFAULT true,
 current_release text, PRIMARY KEY(tenant,base)
);
CREATE TABLE ak.binding (
 tenant text, base text, avatar text, enabled boolean NOT NULL DEFAULT true,
 valid_from timestamptz NOT NULL DEFAULT '-infinity', valid_until timestamptz NOT NULL DEFAULT 'infinity',
 CHECK(valid_from < valid_until), PRIMARY KEY(tenant,base,avatar),
 FOREIGN KEY(tenant,base) REFERENCES ak.base, FOREIGN KEY(tenant,avatar) REFERENCES ak.avatar
);
CREATE INDEX binding_by_avatar ON ak.binding(tenant,avatar,base) WHERE enabled;
CREATE TABLE ak.permission (
 tenant text, base text, actor text, scope text, access_kind text NOT NULL
 CHECK(access_kind IN ('shared_read','knowledge_read','manage')),
 PRIMARY KEY(tenant,base,actor,scope,access_kind),
 FOREIGN KEY(tenant,base) REFERENCES ak.base,
 FOREIGN KEY(tenant,actor,scope) REFERENCES ak.subject
);
CREATE INDEX permission_by_user ON ak.permission(tenant,actor,scope,base);
CREATE TABLE ak.release (
 sealed boolean NOT NULL DEFAULT false, chunk_count bigint NOT NULL DEFAULT 0,
 tenant text, base text, release text, profile text NOT NULL, created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY(tenant,base,release), FOREIGN KEY(tenant,base) REFERENCES ak.base,
 FOREIGN KEY(tenant,profile) REFERENCES ak.profile
);
ALTER TABLE ak.base ADD FOREIGN KEY(tenant,base,current_release) REFERENCES ak.release;
CREATE TABLE ak.document (
 tenant text, base text, document text, source text, PRIMARY KEY(tenant,base,document),
 FOREIGN KEY(tenant,base) REFERENCES ak.base
);
CREATE TABLE ak.document_version (
 tenant text, base text, document text, version text, title text NOT NULL, original_at double precision,
 PRIMARY KEY(tenant,base,document,version), FOREIGN KEY(tenant,base,document) REFERENCES ak.document
);
CREATE TABLE ak.release_entry (
 tenant text, base text, release text, document text, version text NOT NULL,
 PRIMARY KEY(tenant,base,release,document),
 FOREIGN KEY(tenant,base,release) REFERENCES ak.release,
 FOREIGN KEY(tenant,base,document,version) REFERENCES ak.document_version
);
CREATE TABLE ak.chunk (
 tenant text, base text, chunk text, document text NOT NULL, version text NOT NULL, ordinal int NOT NULL,
 body text NOT NULL CHECK(length(body)>0), page int, PRIMARY KEY(tenant,base,chunk),
 UNIQUE(tenant,base,document,version,ordinal),
 FOREIGN KEY(tenant,base,document,version) REFERENCES ak.document_version
);
CREATE TABLE ak.embedding (
 tenant text, base text, chunk text, profile text, dimensions int NOT NULL, embedding public.vector NOT NULL,
 CHECK(public.vector_dims(embedding)=dimensions AND public.vector_norm(embedding)>0),
 PRIMARY KEY(tenant,base,profile,chunk),
 FOREIGN KEY(tenant,base,chunk) REFERENCES ak.chunk,
 FOREIGN KEY(tenant,profile,dimensions) REFERENCES ak.profile(tenant,profile,dimensions)
);
CREATE TABLE ak.memory (
 tenant text, avatar text, actor text, scope text, turn_id text CHECK(turn_id<>''), body text NOT NULL,
 PRIMARY KEY(tenant,avatar,actor,scope,turn_id),
 FOREIGN KEY(tenant,avatar) REFERENCES ak.avatar,
 FOREIGN KEY(tenant,actor,scope) REFERENCES ak.subject
);
CREATE TABLE ak.memory_embedding (
 tenant text, avatar text, actor text, scope text, turn_id text, profile text, dimensions int NOT NULL,
 embedding public.vector NOT NULL CHECK(public.vector_dims(embedding)=dimensions AND public.vector_norm(embedding)>0),
 PRIMARY KEY(tenant,avatar,actor,scope,profile,turn_id),
 FOREIGN KEY(tenant,avatar,actor,scope,turn_id) REFERENCES ak.memory,
 FOREIGN KEY(tenant,profile,dimensions) REFERENCES ak.profile(tenant,profile,dimensions)
);

-- Only the server trusted to build RequestContext holds a database login.
CREATE FUNCTION ak.ctx(k text) RETURNS text LANGUAGE sql STABLE
AS $$ SELECT nullif(current_setting('ak.' || k,true),'') $$;
CREATE FUNCTION ak.authenticated() RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,ak AS $$
 SELECT EXISTS (
  SELECT FROM avatar_access a JOIN tenant t USING(tenant)
  JOIN avatar v USING(tenant,avatar) JOIN subject s USING(tenant,actor,scope)
  WHERE a.tenant=ctx('tenant') AND a.avatar=ctx('avatar') AND a.actor=ctx('actor')
  AND a.scope=ctx('scope') AND t.active AND v.active AND s.active
  AND s.identity_kind=ctx('identity') AND s.policy_version::text=ctx('policy'))
$$;

CREATE FUNCTION ak.allowed_bases(edit boolean) RETURNS SETOF text LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,ak AS $$
 SELECT DISTINCT p.base FROM permission p JOIN binding b USING(tenant,base)
 JOIN base k USING(tenant,base)
 WHERE p.tenant=ctx('tenant') AND p.actor=ctx('actor') AND p.scope=ctx('scope')
 AND b.avatar=ctx('avatar') AND b.enabled AND k.enabled
 AND statement_timestamp() >= b.valid_from AND statement_timestamp()<b.valid_until
 AND authenticated() AND
 CASE WHEN edit THEN session_user='m2_editor' AND p.access_kind='manage'
      AND ctx('identity')='manager' AND ctx('manage')='1'
 ELSE (p.access_kind='shared_read' AND ctx('shared')='1')
   OR (p.access_kind='knowledge_read' AND ctx('private')='1' AND ctx('identity')<>'visitor') END
$$;
CREATE FUNCTION ak.active_chunks() RETURNS TABLE(base text,chunk text,profile text)
 LANGUAGE sql STABLE SECURITY DEFINER SET search_path=pg_catalog,ak AS $$
 SELECT c.base,c.chunk,r.profile FROM base b
 JOIN release r ON (r.tenant,r.base,r.release)=(b.tenant,b.base,b.current_release)
 JOIN release_entry i ON (i.tenant,i.base,i.release)=(r.tenant,r.base,r.release)
 JOIN chunk c ON (c.tenant,c.base,c.document,c.version)=(i.tenant,i.base,i.document,i.version)
 WHERE b.tenant=ctx('tenant') AND b.base IN (SELECT allowed_bases(false))
$$;
CREATE FUNCTION ak.memory_ok(writing boolean) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER
SET search_path=pg_catalog,ak AS $$
 SELECT authenticated() AND ctx('identity')<>'visitor' AND EXISTS (
 SELECT FROM avatar_access a WHERE a.tenant=ctx('tenant') AND a.avatar=ctx('avatar')
 AND a.actor=ctx('actor') AND a.scope=ctx('scope')
 AND CASE WHEN writing THEN a.can_write_memory AND ctx('mw')='1'
 ELSE a.can_read_memory AND ctx('mr')='1' END)
$$;
DO $$
DECLARE tbl text;
BEGIN
 FOREACH tbl IN ARRAY ARRAY['tenant','avatar','subject','avatar_access','profile','base','binding',
 'permission','release','document','document_version','release_entry','chunk','embedding','memory','memory_embedding']
 LOOP
  EXECUTE format('ALTER TABLE ak.%I ENABLE ROW LEVEL SECURITY',tbl);
 END LOOP;
 FOREACH tbl IN ARRAY ARRAY['base','release','document','document_version','release_entry','chunk','embedding']
 LOOP
  EXECUTE format('CREATE POLICY manage ON ak.%I FOR ALL TO m2_editor
    USING (tenant=ak.ctx(''tenant'') AND base IN (SELECT ak.allowed_bases(true)))
    WITH CHECK (tenant=ak.ctx(''tenant'') AND base IN (SELECT ak.allowed_bases(true)))',tbl);
 END LOOP;
 FOREACH tbl IN ARRAY ARRAY['memory','memory_embedding']
 LOOP
  EXECUTE format('CREATE POLICY personal ON ak.%I FOR SELECT TO m2_app
    USING (tenant=ak.ctx(''tenant'') AND avatar=ak.ctx(''avatar'') AND actor=ak.ctx(''actor'')
    AND scope=ak.ctx(''scope'') AND (SELECT ak.memory_ok(false)))',tbl);
  EXECUTE format('CREATE POLICY personal_write ON ak.%I FOR INSERT TO m2_app
    WITH CHECK (tenant=ak.ctx(''tenant'') AND avatar=ak.ctx(''avatar'') AND actor=ak.ctx(''actor'')
    AND scope=ak.ctx(''scope'') AND (SELECT ak.memory_ok(true)))',tbl);
 END LOOP;
END $$;
CREATE POLICY read_base ON ak.base FOR SELECT TO m2_app
 USING(tenant=ak.ctx('tenant') AND base IN (SELECT ak.allowed_bases(false)));
CREATE POLICY read_release ON ak.release FOR SELECT TO m2_app
 USING(tenant=ak.ctx('tenant') AND (base,release) IN (SELECT base,current_release FROM ak.base));
CREATE POLICY read_entries ON ak.release_entry FOR SELECT TO m2_app
 USING(tenant=ak.ctx('tenant') AND (base,release) IN (SELECT base,current_release FROM ak.base));
CREATE POLICY read_documents ON ak.document FOR SELECT TO m2_app
 USING(tenant=ak.ctx('tenant') AND (base,document) IN (SELECT base,document FROM ak.release_entry));
CREATE POLICY read_versions ON ak.document_version FOR SELECT TO m2_app
 USING(tenant=ak.ctx('tenant') AND (base,document,version) IN
       (SELECT base,document,version FROM ak.release_entry));
CREATE POLICY read_chunks ON ak.chunk FOR SELECT TO m2_app
 USING(tenant=ak.ctx('tenant') AND (base,chunk) IN (SELECT base,chunk FROM ak.active_chunks()));
CREATE POLICY read_vectors ON ak.embedding FOR SELECT TO m2_app
 USING(tenant=ak.ctx('tenant') AND (base,chunk,profile) IN (SELECT * FROM ak.active_chunks()));
CREATE POLICY read_profiles ON ak.profile FOR SELECT TO m2_app,m2_editor
 USING(tenant=ak.ctx('tenant') AND profile IN (SELECT profile FROM ak.release));

-- A release switch never exposes a partially built index. Updates to published
-- material are forbidden to application roles; a new publication gets a new ID.
CREATE FUNCTION ak.check_draft() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,ak AS $$
BEGIN
 PERFORM FROM base WHERE tenant=NEW.tenant AND base=NEW.base FOR UPDATE;
 IF TG_TABLE_NAME='release_entry' THEN
   IF EXISTS(SELECT FROM release WHERE tenant=NEW.tenant AND base=NEW.base AND release=NEW.release AND sealed)
   THEN RAISE EXCEPTION 'immutable release'; END IF;
 ELSE
   IF EXISTS(SELECT FROM release_entry i JOIN release r USING(tenant,base,release)
       WHERE i.tenant=NEW.tenant AND i.base=NEW.base AND i.document=NEW.document AND i.version=NEW.version AND r.sealed)
   THEN RAISE EXCEPTION 'immutable document'; END IF;
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER lock_release BEFORE INSERT ON ak.release_entry FOR EACH ROW EXECUTE FUNCTION ak.check_draft();
CREATE TRIGGER lock_chunks BEFORE INSERT ON ak.chunk FOR EACH ROW EXECUTE FUNCTION ak.check_draft();
CREATE FUNCTION ak.publish(b text, v text) RETURNS void LANGUAGE plpgsql SECURITY DEFINER
SET search_path=pg_catalog,ak AS $$
DECLARE t text := ctx('tenant');
BEGIN
 IF NOT EXISTS(SELECT FROM allowed_bases(true) x WHERE x=b) THEN
    RAISE insufficient_privilege; END IF;
 PERFORM FROM base WHERE tenant=t AND base=b FOR UPDATE;
 IF NOT EXISTS(SELECT FROM release r WHERE r.tenant=t AND r.base=b AND r.release=v)
 OR EXISTS (
 SELECT FROM release_entry i JOIN release r USING(tenant,base,release)
 LEFT JOIN chunk c USING(tenant,base,document,version)
 LEFT JOIN embedding e ON (e.tenant,e.base,e.chunk,e.profile)=(c.tenant,c.base,c.chunk,r.profile)
 WHERE i.tenant=t AND i.base=b AND i.release=v AND e.chunk IS NULL)
 THEN RAISE EXCEPTION 'incomplete release'; END IF;
 UPDATE release SET sealed=true,chunk_count=(
    SELECT count(*) FROM release_entry i JOIN chunk c USING(tenant,base,document,version)
    WHERE i.tenant=t AND i.base=b AND i.release=v)
 WHERE tenant=t AND base=b AND release=v;
 UPDATE base SET current_release=v WHERE tenant=t AND base=b;
END $$;
REVOKE ALL ON ALL FUNCTIONS IN SCHEMA ak FROM PUBLIC;
GRANT EXECUTE ON FUNCTION ak.ctx(text),ak.authenticated(),ak.allowed_bases(boolean),
 ak.active_chunks(),ak.memory_ok(boolean) TO m2_app,m2_editor;
GRANT EXECUTE ON FUNCTION ak.publish(text,text) TO m2_editor;
GRANT SELECT ON ak.profile,ak.base,ak.release,ak.release_entry,ak.document,ak.document_version,
 ak.chunk,ak.embedding TO m2_app,m2_editor;
GRANT SELECT, INSERT ON ak.memory,ak.memory_embedding TO m2_app;
GRANT INSERT(tenant,base,release,profile) ON ak.release TO m2_editor;
GRANT INSERT ON ak.release_entry,ak.document,ak.document_version,ak.chunk,ak.embedding TO m2_editor;
