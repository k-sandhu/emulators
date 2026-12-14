"""Shopify Admin GraphQL shop and product operations over the same records as REST."""

from __future__ import annotations

import base64
import inspect
from collections.abc import Awaitable, Callable

from fastapi import FastAPI, Request, Response
from graphql import (
    FragmentDefinitionNode,
    GraphQLError,
    GraphQLResolveInfo,
    build_schema,
    execute,
    get_operation_ast,
    get_variable_values,
    parse,
    validate,
    value_from_ast_untyped,
)
from graphql.execution.collect_fields import collect_fields

from emulators.core.errors import EmulatorError
from emulators.core.provider import ProviderContext
from emulators.core.store import Record

from .auth import AuthContext, _extract_token, authenticate
from .common import DEFAULT_CLIENT_ID

_SCHEMA = build_schema("""
type QueryRoot {
  shop: Shop!
  product(id: ID!): Product
  products(first: Int, after: String, reverse: Boolean = false): ProductConnection!
}
type Mutation {
  productCreate(product: ProductCreateInput!): ProductCreatePayload
  productUpdate(product: ProductUpdateInput!): ProductUpdatePayload
}
schema { query: QueryRoot mutation: Mutation }
type Shop { id: ID! name: String! myshopifyDomain: String! currencyCode: String! plan: ShopPlan! }
type ShopPlan { displayName: String! shopifyPlus: Boolean! }
enum ProductStatus { ACTIVE ARCHIVED DRAFT }
type Product {
  id: ID! title: String! handle: String! vendor: String! productType: String! tags: [String!]!
  status: ProductStatus! descriptionHtml: String! createdAt: String! updatedAt: String!
}
type ProductEdge { cursor: String! node: Product! }
type ProductConnection { edges: [ProductEdge!]! nodes: [Product!]! pageInfo: PageInfo! }
type PageInfo { hasNextPage: Boolean! hasPreviousPage: Boolean! startCursor: String endCursor: String }
input ProductCreateInput { title: String handle: String vendor: String productType: String tags: [String!] status: ProductStatus descriptionHtml: String }
input ProductUpdateInput { id: ID! title: String handle: String vendor: String productType: String tags: [String!] status: ProductStatus descriptionHtml: String }
type UserError { field: [String!] message: String! }
type ProductCreatePayload { product: Product userErrors: [UserError!]! }
type ProductUpdatePayload { product: Product userErrors: [UserError!]! }
""")

_KEYS = {
    "descriptionHtml": "body_html",
    "productType": "product_type",
    "createdAt": "created_at",
    "updatedAt": "updated_at",
}
_RATES = {"basic": 100, "advanced": 200, "shopify_plus": 1000, "enterprise": 2000}


def _product(record: Record) -> Record:
    return {
        "id": record["admin_graphql_api_id"],
        "title": record["title"],
        "handle": record["handle"],
        "vendor": record["vendor"],
        "status": record["status"].upper(),
        "tags": [s.strip() for s in record["tags"].split(",") if s.strip()],
        **{key: record[value] or "" for key, value in _KEYS.items()},
    }


def _product_id(value: str) -> str:
    key = value.removeprefix("gid://shopify/Product/")
    if key == value or not key.isdecimal():
        raise GraphQLError("Invalid global id", extensions={"code": "BAD_USER_INPUT"})
    return key


def _authorize(actor: AuthContext, scope: str) -> None:
    try:
        actor.require_scope(scope)
    except EmulatorError as exc:
        raise GraphQLError(
            f"Access denied. Required access: {scope}.", extensions={"code": "ACCESS_DENIED"}
        ) from exc


def _cursor(record: Record) -> str:
    return base64.b64encode(str(record["id"]).encode()).decode()


def register(
    app: FastAPI,
    ctx: ProviderContext,
    create: Callable[..., Awaitable[Record]],
    update: Callable[..., Awaitable[Record]],
) -> None:
    @app.post("/admin/api/{version}/graphql.json")
    async def admin(request: Request, response: Response, version: str, body: Record) -> Record:
        actor = authenticate(request, ctx)
        shop = ctx.store.collection("shop").get("shop")
        if shop is None:
            raise EmulatorError(404, {"errors": "Not Found"})
        response.headers["X-Shopify-API-Version"] = version
        variables = body.get("variables") or {}
        name = body.get("operationName")
        if not isinstance(body.get("query"), str) or not isinstance(variables, dict):
            return {"errors": [{"message": "Expected a GraphQL query string and a variables object."}]}
        try:
            document = parse(body["query"], max_tokens=10000)
        except GraphQLError as exc:
            return {"errors": [exc.formatted]}
        errors = validate(_SCHEMA, document)
        if errors:
            return {"errors": [e.formatted for e in errors]}
        operation = get_operation_ast(document, name)
        if not operation:
            return {"errors": [{"message": "A single named operation must be selected."}]}
        values = get_variable_values(_SCHEMA, operation.variable_definitions or (), variables)
        if isinstance(values, list):
            return {"errors": [e.formatted for e in values]}
        fragments = {
            node.name.value: node for node in document.definitions if isinstance(node, FragmentDefinitionNode)
        }
        root_type = _SCHEMA.get_root_type(operation.operation)
        if not root_type:
            return {"errors": [{"message": "Unsupported operation."}]}
        fields = collect_fields(_SCHEMA, fragments, values, root_type, operation.selection_set)
        cost = 0
        for nodes in fields.values():
            node = nodes[0]
            if node.name.value == "products":
                args = {a.name.value: value_from_ast_untyped(a.value, values) for a in node.arguments}
                first = args.get("first")
                if not isinstance(first, int) or not 0 <= first <= 250:
                    return {"errors": [{"message": "Specify first between 0 and 250."}]}
                cost += 2 + first
            else:
                cost += 10 if operation.operation.value == "mutation" else 1
        if cost > 1000:
            return {
                "errors": [
                    {
                        "message": "Query cost exceeds the single query max cost limit of 1000.",
                        "extensions": {"code": "MAX_COST_EXCEEDED", "cost": cost, "maxCost": 1000},
                    }
                ]
            }
        grant = ctx.tokens.resolve(_extract_token(request))
        key = f"{shop['id']}:{grant.client_id if grant else DEFAULT_CLIENT_ID}"
        rate = _RATES.get(shop["plan_name"], 100)
        maximum = 20 * rate
        buckets = ctx.store.collection("_graphql_limits")
        now = ctx.clock.now().timestamp()
        bucket = buckets.get(key) or {"id": key, "at": now, "available": maximum}
        remaining = min(maximum, bucket["available"] + max(0, now - bucket["at"]) * rate)
        status = {"maximumAvailable": maximum, "currentlyAvailable": int(remaining), "restoreRate": rate}
        usage = {"requestedQueryCost": cost, "actualQueryCost": None, "throttleStatus": status}
        if remaining < cost:
            return {
                "errors": [{"message": "Throttled", "extensions": {"code": "THROTTLED"}}],
                "extensions": {"cost": usage},
            }
        bucket.update(available=remaining - cost, at=now)
        buckets.put(bucket)
        refund = 0

        def product(info: GraphQLResolveInfo, id: str) -> Record | None:
            _authorize(actor, "read_products")
            row = ctx.store.collection("products").get(_product_id(id))
            return _product(row) if row else None

        def products(
            info: GraphQLResolveInfo, first: int, after: str | None = None, reverse: bool = False
        ) -> Record:
            nonlocal refund
            _authorize(actor, "read_products")
            rows = sorted(ctx.store.collection("products").values(), key=lambda r: r["id"], reverse=reverse)
            start = 0
            if after is not None:
                start = next((i + 1 for i, r in enumerate(rows) if _cursor(r) == after), 0)
                if not start:
                    raise GraphQLError("Invalid cursor.")
            page = rows[start : start + first]
            refund += first - len(page)
            edges = [{"cursor": _cursor(row), "node": _product(row)} for row in page]
            return {
                "nodes": [edge["node"] for edge in edges],
                "edges": edges,
                "pageInfo": {
                    "hasNextPage": start + first < len(rows),
                    "hasPreviousPage": start > 0,
                    "startCursor": edges[0]["cursor"] if edges else None,
                    "endCursor": edges[-1]["cursor"] if edges else None,
                },
            }

        async def mutate(info: GraphQLResolveInfo, product: Record) -> Record:
            _authorize(actor, "write_products")
            data = {_KEYS.get(k, k): v for k, v in product.items() if k != "id"}
            try:
                if info.field_name == "productCreate":
                    result = await create(request, {"product": data})
                else:
                    result = await update(request, int(_product_id(product["id"])), {"product": data})
            except EmulatorError as exc:
                details = exc.body.get("errors")
                if not isinstance(details, dict):
                    details = {"id": [str(details)]}
                return {
                    "product": None,
                    "userErrors": [
                        {"field": ["product", field], "message": msg}
                        for field, messages in details.items()
                        for msg in messages
                    ],
                }
            return {"product": _product(result["product"]), "userErrors": []}

        roots = {
            "shop": {
                "id": shop["admin_graphql_api_id"],
                "name": shop["name"],
                "myshopifyDomain": shop["myshopify_domain"],
                "currencyCode": shop["currency"],
                "plan": {"displayName": shop["plan_display_name"], "shopifyPlus": rate >= 1000},
            },
            "product": product,
            "products": products,
            "productCreate": mutate,
            "productUpdate": mutate,
        }
        result = execute(_SCHEMA, document, root_value=roots, variable_values=variables, operation_name=name)
        if inspect.isawaitable(result):
            result = await result
        bucket["available"] = min(maximum, bucket["available"] + refund)
        status["currentlyAvailable"] = int(bucket["available"])
        usage["actualQueryCost"] = cost - refund
        return {**result.formatted, "extensions": {"cost": usage}}
