/**
 * Names for the ids a compose request and its results carry: a person's
 * display name, a channel's label. Read from the leaf's shared map and channel
 * queries, so they match MAP and CHANNELS; an unknown id reads as itself.
 */

import { useMemo } from "react";
import { useChannels, useRoleMap } from "../queries";

export function useRecipientNames() {
  const mapQ = useRoleMap();
  const chQ = useChannels({ status: "active" });
  return useMemo(() => {
    const persons = new Map((mapQ.data?.persons ?? []).map((p) => [p.id, p.display_name]));
    const channels = new Map((chQ.data?.channels ?? []).map((c) => [c.id, c.label]));
    return {
      person: (id: string) => persons.get(id) ?? id,
      channel: (id: string | null) => (id ? channels.get(id) ?? id : null),
    };
  }, [mapQ.data, chQ.data]);
}
