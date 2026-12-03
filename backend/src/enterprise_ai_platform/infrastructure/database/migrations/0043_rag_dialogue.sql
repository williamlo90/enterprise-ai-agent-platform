-- Owner-authorized dialogue context. The worker includes assistant content only
-- when its document dependencies are present in the freshly authorized retrieval.
ALTER TABLE {schema}.rag_citations DROP CONSTRAINT rag_citations_quote_check;
ALTER TABLE {schema}.rag_citations ADD CONSTRAINT rag_citations_quote_check CHECK(length(quote) BETWEEN 1 AND 384);
ALTER FUNCTION {schema}.rag_call(text,jsonb) RENAME TO _rag_without_dialogue;
REVOKE ALL ON FUNCTION {schema}._rag_without_dialogue(text,jsonb) FROM PUBLIC,{access_role};
CREATE FUNCTION {schema}.rag_call(operation text,payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;dialogue jsonb;
BEGIN
 result:={schema}._rag_without_dialogue(operation,payload);
 IF operation='input' AND result->>'status'='ok' THEN
  SELECT coalesce(jsonb_agg(jsonb_build_object('role',CASE WHEN h.author_kind='human' THEN 'user' ELSE 'assistant' END,'text',h.body,'sources',h.sources) ORDER BY h.sequence),'[]'::jsonb) INTO dialogue FROM (
   SELECT m.author_kind,m.body,m.sequence,
    coalesce((SELECT jsonb_agg(DISTINCT d.resource_id::text) FROM {schema}.source_dependencies d WHERE d.tenant_id=m.tenant_id AND d.run_id=m.run_id AND d.source_system='platform' AND d.resource_type='document_version'),'[]'::jsonb) AS sources
   FROM {schema}.runs r
   JOIN {schema}.conversations c ON c.tenant_id=r.tenant_id AND c.id=r.conversation_id AND c.owner_principal_id=r.actor_id
   JOIN {schema}.messages current_message ON current_message.tenant_id=r.tenant_id AND current_message.id=r.input_message_id
   JOIN {schema}.messages m ON m.tenant_id=c.tenant_id AND m.conversation_id=c.id
   WHERE r.tenant_id=(payload->>'tenant_id')::uuid AND r.id=(payload->>'run_id')::uuid AND m.sequence<current_message.sequence
    AND ((m.author_kind='human' AND m.author_principal_id=c.owner_principal_id) OR
     (m.author_kind='model' AND m.output_kind IN ('answer','clarification','insufficient_evidence') AND NOT EXISTS(SELECT 1 FROM {schema}.source_dependencies d WHERE d.tenant_id=m.tenant_id AND d.run_id=m.run_id AND d.source_system<>'platform')))
    AND octet_length(m.body)<=1000
   ORDER BY m.sequence DESC LIMIT 4
  ) h;
  result:=result||jsonb_build_object('history',dialogue);
 END IF;
 RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION {schema}.rag_call(text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION {schema}.rag_call(text,jsonb) TO {access_role};
