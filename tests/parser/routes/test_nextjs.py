from __future__ import annotations


from .detection import _routes


def test_nextjs_app_router_methods_dynamic_and_groups():
    src = "export async function GET(req) {}\nexport const POST = async () => {}\n"
    routes = _routes("src/app/(shop)/api/users/[id]/route.ts", src, "typescript")
    assert routes == {("GET", "/api/users/{id}"), ("POST", "/api/users/{id}")}


def test_nextjs_catch_all_and_reexport_list():
    src = "async function handler() {}\nexport { handler as GET, handler as DELETE }\n"
    assert _routes("app/api/files/[...path]/route.js", src, "javascript") == {
        ("GET", "/api/files/{path}"),
        ("DELETE", "/api/files/{path}"),
    }


def test_nextjs_ignores_unrelated_files_and_comments():
    src = "export function GET() {}\n"
    assert _routes("app/api/users/page.ts", src, "typescript") == set()
    assert _routes("lib/route.ts", src, "typescript") == set()
    assert _routes("app/_private/route.ts", src, "typescript") == set()
    commented = "/*\nexport function GET() {}\n*/\n// export function POST() {}\n"
    assert _routes("app/api/x/route.ts", commented, "typescript") == set()
    assert (
        _routes("app/api/x/route.ts", "export function helper() {}\n", "typescript")
        == set()
    )


def test_nextjs_literal_export_is_not_an_endpoint():
    src = (
        "export const GET = 1\n"
        "export const POST = 'x'\n"
        "export const PUT = null\n"
        "export const PATCH = { a: 1 }\n"
        "export const DELETE = [1]\n"
    )
    assert _routes("app/api/x/route.ts", src, "typescript") == set()


def test_nextjs_function_valued_exports_still_detected():
    src = (
        "export const GET = async () => Response.json({})\n"
        "export const POST = async (req: Request) => { return new Response() }\n"
        "export const PUT = withAuth(async () => {})\n"
        "export const PATCH = handler\n"
        "export const DELETE = function () {}\n"
        "export const HEAD: Handler = async () => new Response()\n"
        "export const OPTIONS = async\n"
    )
    assert _routes("app/api/x/route.ts", src, "typescript") == {
        ("GET", "/api/x"),
        ("POST", "/api/x"),
        ("PUT", "/api/x"),
        ("PATCH", "/api/x"),
        ("DELETE", "/api/x"),
        ("HEAD", "/api/x"),
        ("OPTIONS", "/api/x"),
    }
