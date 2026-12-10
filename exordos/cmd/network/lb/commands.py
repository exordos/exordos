#    Copyright 2025 Genesis Corporation.
#
#    All Rights Reserved.
#
#    Licensed under the Apache License, Version 2.0 (the "License"); you may
#    not use this file except in compliance with the License. You may obtain
#    a copy of the License at
#
#         http://www.apache.org/licenses/LICENSE-2.0
#
#    Unless required by applicable law or agreed to in writing, software
#    distributed under the License is distributed on an "AS IS" BASIS, WITHOUT
#    WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the
#    License for the specific language governing permissions and limitations
#    under the License.
from __future__ import annotations

import rich_click as click

from exordos import constants as c
from exordos.clients import base_client
from exordos.cmd import base
from exordos.common import table

ENTITY = "load_balancer"
ENTITY_COLLECTION = c.LB_COLLECTION
FIELDS_MAP = {
    "UUID": "uuid",
    "Project": "project_id",
    "Name": "name",
    "ipsv4": "ipsv4",
    "Type": "type",
    "Status": "status",
}


lbs_group = base.create_entity_group(
    ENTITY, ENTITY_COLLECTION, FIELDS_MAP, add_tags_command=True
)


@click.command(
    "info",
    help="Show load balancer details with vhosts, routes and backend_pools",
)
@click.argument(
    "uuid",
    type=str,
    required=True,
)
@click.option(
    "--output",
    "-o",
    default=c.DEFAULT_TABLE_FORMAT,
    type=click.Choice(c.TABLE_FORMATS, case_sensitive=False),
    help="the output format, defaults to table",
)
@click.pass_context
def info_cmd(ctx: click.Context, uuid: str, output: str) -> None:
    client = base_client.get_user_api_client(ctx.obj.auth_data)

    # Show LB details
    lb_data = base_client.get_entity(client, ENTITY_COLLECTION, uuid)
    table.show_data(lb_data, output)

    # Show associated vhosts
    vhosts = base_client.list_entities(
        client, c.VHOST_COLLECTION.format(lb_uuid=lb_data["uuid"])
    )
    if vhosts:
        from exordos.cmd.network.routes import commands
        from exordos.cmd.network.vhosts import commands as vhosts_commands

        table.print_table(table.fill_table(vhosts, vhosts_commands.FIELDS_MAP), output)

        # Show routes of every vhost
        for vhost in vhosts:
            routes = base_client.list_entities(
                client,
                c.ROUTE_COLLECTION.format(
                    lb_uuid=lb_data["uuid"], vhost_uuid=vhost["uuid"]
                ),
            )
            if routes:
                table.print_table(
                    table.fill_table(routes, commands.FIELDS_MAP),
                    output,
                    msg=f"Routes of vhost {vhost.get('name') or vhost['uuid']}:",
                )

    # Show associated backend_pools
    backend_pools = base_client.list_entities(
        client, c.BACKEND_POOL_COLLECTION.format(lb_uuid=lb_data["uuid"])
    )
    if backend_pools:
        from exordos.cmd.network.backend_pools import commands as backend_pools_commands

        table.print_table(
            table.fill_table(backend_pools, backend_pools_commands.FIELDS_MAP), output
        )


lbs_group.add_command(info_cmd, aliases=["i"])
