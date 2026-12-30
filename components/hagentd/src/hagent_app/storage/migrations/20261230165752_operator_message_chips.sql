-- TASK-292.13: an operator message keeps the chips of its send time in its
-- item. Each older message whose declaration did not change since the send
-- gets them now. The labels of the other older messages are not known.
UPDATE machine_inbox
SET data = json_set(data, '$.chips', json((
    SELECT json_group_array(json_object(
        'key', o.value ->> '$.key',
        'label', o.value ->> '$.label',
        'value_label', CASE
            WHEN o.value ->> '$.type' = 'toggle' THEN
                CASE WHEN machine_inbox.data ->> ('$.options.' || (o.value ->> '$.key'))
                    THEN 'On' ELSE 'Off' END
            ELSE (
                SELECT c.value ->> '$.label'
                FROM json_each(o.value, '$.choices') AS c
                WHERE c.value ->> '$.value'
                    = machine_inbox.data ->> ('$.options.' || (o.value ->> '$.key'))
            )
        END
    ))
    FROM machine_options AS m, json_each(m.options) AS o
    WHERE m.agent_id = machine_inbox.agent_id
        AND machine_inbox.data ->> ('$.options.' || (o.value ->> '$.key'))
            <> o.value ->> '$.default'
)))
WHERE kind = 'message' AND cause = 'operator' AND json_valid(data)
    AND data ->> '$.options_version' = (
        SELECT version FROM machine_options AS m
        WHERE m.agent_id = machine_inbox.agent_id
    );
