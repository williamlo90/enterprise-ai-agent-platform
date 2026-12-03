-- Retain the existing authorization, lease and budget gates. Conversation
-- context is human-authored topic information only, never policy evidence.
ALTER FUNCTION {schema}.rag_call(text,jsonb) RENAME TO _rag_without_followup;
REVOKE ALL ON FUNCTION {schema}._rag_without_followup(text,jsonb) FROM PUBLIC,{access_role};
CREATE FUNCTION {schema}.rag_call(operation text,payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog AS $$
DECLARE result jsonb;previous text;
BEGIN
 result:={schema}._rag_without_followup(operation,payload);
 IF operation='input' AND result->>'status'='ok' AND result->>'prior_question' IS NULL THEN
  SELECT string_agg(topic.body,' ' ORDER BY topic.sequence) INTO previous FROM (
   SELECT m.body,m.sequence FROM {schema}.runs r
   JOIN {schema}.conversations c ON c.tenant_id=r.tenant_id AND c.id=r.conversation_id AND c.owner_principal_id=r.actor_id
   JOIN {schema}.messages current_message ON current_message.tenant_id=r.tenant_id AND current_message.id=r.input_message_id
   JOIN {schema}.messages m ON m.tenant_id=c.tenant_id AND m.conversation_id=c.id AND m.author_principal_id=c.owner_principal_id
   WHERE r.tenant_id=(payload->>'tenant_id')::uuid AND r.id=(payload->>'run_id')::uuid
    AND m.author_kind='human' AND m.sequence<current_message.sequence
   ORDER BY m.sequence DESC LIMIT 2
  ) topic;
  IF length(previous)<=200 AND octet_length(previous)<=400 THEN
   result:=result||jsonb_build_object('previous_question',previous);
  END IF;
 END IF;
 RETURN result;
END;
$$;
REVOKE ALL ON FUNCTION {schema}.rag_call(text,jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION {schema}.rag_call(text,jsonb) TO {access_role};
