-- TASK-98: remove each private store that a code agent still owns.
--
-- Before TASK-66.17 the app made a private store for a code agent too.
-- From TASK-66.17 to TASK-98 a start-up step (retire_code_private_stores)
-- removed these stores. It deleted an empty store. It kept a store with
-- data as a shared store '<agent>_notes' with no owner (private = 0), at
-- the request of the operator. This migration does not touch these shared
-- stores.
--
-- After the start-up step, this migration finds no row on a live
-- database. It is the last guard: it deletes each store that is still
-- private = 1 and owned by a code agent, also a deleted one. The foreign
-- keys delete the items, the versions and the search passages of the
-- store. First it removes the attachment of the store from each version of
-- the owner, so that a later save of the agent does not fail with
-- store_not_found. Both statements touch only the rows of these stores and
-- their owners, so they are small.
--
-- The release before this migration reads a definition with no
-- attachment of the store. So this migration needs no revert file.

UPDATE agent_versions
SET definition = json_set(
    definition,
    '$.knowledge',
    (
        SELECT json_group_array(json(k.value))
        FROM json_each(agent_versions.definition, '$.knowledge') AS k
        WHERE json_extract(k.value, '$.store_id') NOT IN (
            SELECT s.id FROM knowledge_stores AS s
            WHERE s.private = 1 AND s.owner_agent_id = agent_versions.agent_id
        )
    )
)
WHERE agent_id IN (
    SELECT s.owner_agent_id
    FROM knowledge_stores AS s
    JOIN agents AS a ON a.id = s.owner_agent_id
    WHERE s.private = 1 AND a.kind = 'code'
)
    AND json_valid(definition)
    AND json_type(definition, '$.knowledge') = 'array';

DELETE FROM knowledge_stores
WHERE private = 1
    AND owner_agent_id IN (SELECT id FROM agents WHERE kind = 'code');
