"""Framework-specific parser and scan regression tests."""

from __future__ import annotations

from copy import deepcopy
from pathlib import Path

from deepdoc.config import DEFAULT_CONFIG
from deepdoc.parser.api_detector import detect_endpoints
from deepdoc.planner import scan_repo


def test_django_detects_class_views_and_drf_router_actions():
    content = """
from django.urls import include, path, re_path
from django.views import View
from rest_framework.decorators import action, api_view
from rest_framework.routers import DefaultRouter
from rest_framework.viewsets import ModelViewSet


@api_view(["GET", "POST"])
def health(request):
    pass


class ReportView(View):
    def get(self, request, slug):
        pass


class UserViewSet(ModelViewSet):
    def list(self, request):
        pass

    def retrieve(self, request, pk=None):
        pass

    def create(self, request):
        pass

    def destroy(self, request, pk=None):
        pass

    @action(detail=True, methods=["GET"], url_path="stats")
    def stats(self, request, pk=None):
        pass


router = DefaultRouter()
router.register("users", UserViewSet, basename="user")

urlpatterns = [
    path("health/", health),
    re_path(r"^reports/(?P<slug>[-\\w]+)/$", ReportView.as_view()),
    path("api/", include(router.urls)),
]
"""

    endpoints = detect_endpoints(Path("urls.py"), content, "python")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}

    assert ("GET", "/health", "health") in method_paths
    assert ("POST", "/health", "health") in method_paths
    assert ("GET", "/reports/{slug}", "ReportView") in method_paths
    assert ("GET", "/api/users", "UserViewSet.list") in method_paths
    assert ("POST", "/api/users", "UserViewSet.create") in method_paths
    assert ("GET", "/api/users/{id}", "UserViewSet.retrieve") in method_paths
    assert ("DELETE", "/api/users/{id}", "UserViewSet.destroy") in method_paths
    assert ("GET", "/api/users/{id}/stats", "UserViewSet.stats") in method_paths


def test_django_detects_sync_to_async_wrapped_async_and_generic_views():
    content = """
from django.urls import path
from django.views.generic import View, ListView
from POSAdmin.connection_handler import sync_to_async


class StoresDataView(ListView):
    model = object


class OrderNotificationView(View):
    async def post(self, request):
        pass


urlpatterns = [
    path("", sync_to_async(StoresDataView.as_view(), thread_sensitive=False)),
    path("order-notification/", sync_to_async(OrderNotificationView.as_view(), thread_sensitive=False)),
]
"""

    endpoints = detect_endpoints(Path("urls.py"), content, "python")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}

    assert ("GET", "/", "StoresDataView") in method_paths
    assert ("POST", "/order-notification", "OrderNotificationView") in method_paths


def test_django_infers_function_view_methods_from_request_usage():
    content = """
from django.urls import path


def add_machine(request):
    if request.method == "POST":
        return None
    return None


def list_records(request):
    value = request.GET.get("q")
    return value


urlpatterns = [
    path("add-machine/", add_machine),
    path("records/", list_records),
]
"""

    endpoints = detect_endpoints(Path("urls.py"), content, "python")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}

    assert ("POST", "/add-machine", "add_machine") in method_paths
    assert ("GET", "/records", "list_records") in method_paths


def test_express_detects_mounted_router_prefixes_and_chained_routes():
    content = """
const express = require('express')
const app = express()
const router = express.Router()
const adminRouter = express.Router()

router.route('/users').get(auth, listUsers).post(createUser)
adminRouter.get('/stats', requireAdmin, statsHandler)
router.use('/admin', adminRouter)
app.use('/api/v1', router)
"""

    endpoints = detect_endpoints(Path("server.js"), content, "javascript")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}

    assert method_paths == {
        ("GET", "/api/v1/users", "listUsers"),
        ("POST", "/api/v1/users", "createUser"),
        ("GET", "/api/v1/admin/stats", "statsHandler"),
    }


def test_express_scan_keeps_chains_and_mounts_separate(tmp_path):
    source = """
const express = require('express')
const app = express()
const router = express.Router()
router.route('/users')
  .get(listUsers)
  /* COMMENT */
  .patch(editUser)
router.post('/orders', createOrder)
app.use('/v1', router)
app.use('/v2', router)
"""
    (tmp_path / "server.js").write_text(source.replace("COMMENT", "x" * 850))
    endpoints = scan_repo(tmp_path, {}).api_endpoints
    expected = [
        ("GET", "/users", "listUsers"),
        ("PATCH", "/users", "editUser"),
        ("POST", "/orders", "createOrder"),
    ]
    assert sorted((ep["method"], ep["path"], ep["handler"]) for ep in endpoints) == sorted(
        (method, prefix + path, handler)
        for method, path, handler in expected for prefix in ("/v1", "/v2")
    )


def test_fastify_detects_registered_plugin_prefixes_and_schema():
    content = """
const fastify = require('fastify')()

async function apiRoutes(instance) {
  instance.get('/users', {
    schema: {
      body: { type: 'object' },
      response: { 200: { type: 'object' } },
    },
  }, listUsers)

  instance.route({
    method: 'POST',
    url: '/users',
    schema: {
      body: { type: 'object' },
      response: { 201: { type: 'object' } },
    },
    handler: createUser,
  })
}

fastify.register(apiRoutes, { prefix: '/api/v1' })
"""

    endpoints = detect_endpoints(Path("server.js"), content, "javascript")
    by_key = {(ep.method, ep.path): ep for ep in endpoints}

    assert ("GET", "/api/v1/users") in by_key
    assert ("POST", "/api/v1/users") in by_key
    assert by_key[("GET", "/api/v1/users")].request_body
    assert by_key[("GET", "/api/v1/users")].response_type
    assert by_key[("POST", "/api/v1/users")].handler == "createUser"


def test_fastify_detects_route_hooks_as_middleware():
    content = """
const fastify = require('fastify')()

async function apiRoutes(instance) {
  instance.get('/users', {
    preHandler: [auth, audit],
    schema: {
      body: { type: 'object' },
      response: { 200: { type: 'object' } },
    },
  }, listUsers)

  instance.route({
    method: 'POST',
    url: '/users',
    onRequest: [auth],
    preValidation: validateUser,
    handler: createUser,
  })
}

fastify.register(apiRoutes, { prefix: '/api/v1' })
"""

    endpoints = detect_endpoints(Path("server.js"), content, "javascript")
    by_key = {(ep.method, ep.path): ep for ep in endpoints}

    assert by_key[("GET", "/api/v1/users")].middleware == ["auth", "audit"]
    assert by_key[("POST", "/api/v1/users")].middleware == ["auth", "validateUser"]


def test_go_detects_grouped_routes_and_middleware():
    content = """
package main

func main() {
    router := gin.New()
    api := router.Group("/api", auth)
    v1 := api.Group("/v1")
    admin := v1.Group("/admin", audit)

    router.GET("/health", healthHandler)
    admin.GET("/users", listUsers)
    admin.POST("/users", createUser)
}
"""

    endpoints = detect_endpoints(Path("main.go"), content, "go")
    by_key = {(ep.method, ep.path): ep for ep in endpoints}

    assert by_key[("GET", "/health")].handler == "healthHandler"
    assert by_key[("GET", "/api/v1/admin/users")].handler == "listUsers"
    assert by_key[("GET", "/api/v1/admin/users")].middleware == ["auth", "audit"]
    assert by_key[("POST", "/api/v1/admin/users")].handler == "createUser"


def test_falcon_detects_app_middleware_on_routes():
    content = """
import falcon

app = falcon.App(middleware=[AuthMiddleware(), TraceMiddleware()])

class Login:
    def on_post(self, req, res):
        pass

app.add_route('/login', Login())
"""

    endpoints = detect_endpoints(Path("app.py"), content, "python")
    endpoint = next(
        ep for ep in endpoints if ep.path == "/login" and ep.method == "POST"
    )

    assert endpoint.middleware == ["AuthMiddleware", "TraceMiddleware"]


def test_falcon_inherited_responders_from_base_class():
    content = """
import falcon

class BaseResource:
    def on_get(self, req, res):
        pass
    def on_delete(self, req, res):
        pass

class UserResource(BaseResource):
    def on_post(self, req, res):
        pass

app = falcon.App()
app.add_route('/users', UserResource())
"""
    endpoints = detect_endpoints(Path("app.py"), content, "python")
    user_endpoints = [ep for ep in endpoints if ep.path == "/users"]
    methods = {ep.method for ep in user_endpoints}
    assert "GET" in methods, "inherited on_get not detected"
    assert "POST" in methods, "own on_post not detected"
    assert "DELETE" in methods, "inherited on_delete not detected"


def test_scan_repo_detects_vue_projects_and_sfc_signals(tmp_path):
    repo_root = tmp_path / "vue-app"
    component_dir = repo_root / "src" / "components"
    component_dir.mkdir(parents=True)

    (repo_root / "package.json").write_text(
        '{"dependencies": {"vue": "^3.4.0", "vue-router": "^4.3.0", "pinia": "^2.1.0"}}',
        encoding="utf-8",
    )
    (component_dir / "UserList.vue").write_text(
        """
<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { storeToRefs } from 'pinia'
import { useUsersStore } from '@/stores/users'
import { useFeatureFlag } from '@/composables/feature'

defineOptions({ name: 'UserList' })
const props = defineProps<{ teamId: string }>()
const emit = defineEmits(['select'])
const model = defineModel<string>('selectedId')
defineSlots<{ default: (props: { active: boolean }) => any }>()

const route = useRoute()
const router = useRouter()
const usersStore = useUsersStore()
const userRefs = storeToRefs(usersStore)
const users = computed(() => [])
</script>

<template>
  <UserCard />
  <slot name="default" />
</template>
""",
        encoding="utf-8",
    )

    cfg = deepcopy(DEFAULT_CONFIG)
    scan = scan_repo(repo_root, cfg)

    assert "vue" in scan.frameworks_detected
    assert scan.languages.get("vue") == 1

    parsed = scan.parsed_files["src/components/UserList.vue"]
    symbol_names = {symbol.name for symbol in parsed.symbols}

    assert "UserList" in symbol_names
    assert "props" in symbol_names
    assert "emit" in symbol_names
    assert "model" in symbol_names
    assert "slots" in symbol_names
    assert "components" in symbol_names
    assert "router" in symbol_names
    assert "route" in symbol_names
    assert "pinia" in symbol_names


def test_scan_repo_resolves_express_mounts_across_files(tmp_path):
    repo_root = tmp_path / "sync-app"
    routes_dir = repo_root / "src" / "api" / "routes"
    controllers_dir = repo_root / "src" / "api" / "controllers"
    routes_dir.mkdir(parents=True)
    controllers_dir.mkdir(parents=True)

    (repo_root / "index.js").write_text(
        """
const express = require('express');
const apiRoutes = require('./src/api/routes');
const app = express();

app.use('/api/v1', apiRoutes);
""",
        encoding="utf-8",
    )
    (routes_dir / "index.js").write_text(
        """
const express = require('express');
const webhookRoutes = require('./webhookRoutes');
const router = express.Router();

router.use('/webhook', webhookRoutes);
module.exports = router;
""",
        encoding="utf-8",
    )
    (routes_dir / "webhookRoutes.js").write_text(
        """
const express = require('express');
const webhookController = require('../controllers/webhookController');
const router = express.Router();

router.post('/orderstatus', webhookController.handleOrderStatus);
module.exports = router;
""",
        encoding="utf-8",
    )
    (controllers_dir / "webhookController.js").write_text(
        """
exports.handleOrderStatus = (req, res) => res.json({ ok: true });
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoint = next(
        ep
        for ep in scan.api_endpoints
        if ep["handler"] == "webhookController.handleOrderStatus"
    )

    assert endpoint["method"] == "POST"
    assert endpoint["path"] == "/api/v1/webhook/orderstatus"
    assert endpoint["route_file"] == "src/api/routes/webhookRoutes.js"
    assert endpoint["handler_file"] == "src/api/controllers/webhookController.js"
    assert endpoint["file"] == "src/api/controllers/webhookController.js"


def test_scan_repo_resolves_falcon_prefixes_and_imported_resources(tmp_path):
    repo_root = tmp_path / "falcon-app"
    controllers_dir = repo_root / "controllers"
    controllers_dir.mkdir(parents=True)

    (repo_root / "settings.py").write_text(
        """
API_PREFIX = '/api/v2'
NEW_API_PREFIX = '/api/v3'
""",
        encoding="utf-8",
    )
    (repo_root / "main.py").write_text(
        """
import falcon
import settings
from controllers import AuthController

app = falcon.App()
app.add_route(settings.API_PREFIX + '/login', AuthController.Login())
app.add_route(settings.NEW_API_PREFIX + '/login', AuthController.RecaptchaLogin())
""",
        encoding="utf-8",
    )
    (controllers_dir / "AuthController.py").write_text(
        """
class Login:
    def on_get(self, req, res):
        pass

    def on_post(self, req, res):
        pass


class RecaptchaLogin:
    def on_post(self, req, res):
        pass
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    method_paths = {
        (ep["method"], ep["path"], ep["handler"], ep["handler_file"])
        for ep in scan.api_endpoints
    }

    assert (
        "GET",
        "/api/v2/login",
        "AuthController.Login.on_get",
        "controllers/AuthController.py",
    ) in method_paths
    assert (
        "POST",
        "/api/v2/login",
        "AuthController.Login.on_post",
        "controllers/AuthController.py",
    ) in method_paths
    assert (
        "POST",
        "/api/v3/login",
        "AuthController.RecaptchaLogin.on_post",
        "controllers/AuthController.py",
    ) in method_paths


def test_scan_repo_resolves_falcon_package_exported_resources(tmp_path):
    repo_root = tmp_path / "falcon-export"
    controllers_dir = repo_root / "controllers"
    controllers_dir.mkdir(parents=True)

    (repo_root / "main.py").write_text(
        """
import falcon
from controllers import LoginResource

app = falcon.App()
app.add_route('/login', LoginResource())
""",
        encoding="utf-8",
    )
    (controllers_dir / "__init__.py").write_text(
        "from .auth import LoginResource\n",
        encoding="utf-8",
    )
    (controllers_dir / "auth.py").write_text(
        """
class LoginResource:
    def on_post(self, req, res):
        pass
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoint = next(ep for ep in scan.api_endpoints if ep["path"] == "/login")

    assert endpoint["handler"] == "LoginResource.on_post"
    assert endpoint["handler_file"] == "controllers/auth.py"


def test_scan_repo_resolves_fastify_imported_plugin_prefixes_hooks_and_handler_files(
    tmp_path,
):
    repo_root = tmp_path / "fastify-app"
    routes_dir = repo_root / "routes"
    controllers_dir = repo_root / "controllers"
    routes_dir.mkdir(parents=True)
    controllers_dir.mkdir(parents=True)

    (repo_root / "server.js").write_text(
        """
const fastify = require('fastify')()
const usersRoutes = require('./routes/users')

fastify.addHook('onRequest', trace)
fastify.register(usersRoutes, { prefix: '/api/v1', preHandler: [auth] })
""",
        encoding="utf-8",
    )
    (routes_dir / "users.js").write_text(
        """
const usersController = require('../controllers/usersController')

async function usersRoutes(instance) {
  instance.addHook('preHandler', audit)
  instance.get('/users', usersController.listUsers)
}

module.exports = usersRoutes
""",
        encoding="utf-8",
    )
    (controllers_dir / "usersController.js").write_text(
        "exports.listUsers = async (req, reply) => reply.send([])\n",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoint = next(ep for ep in scan.api_endpoints if ep["path"] == "/api/v1/users")

    assert endpoint["handler"] == "usersController.listUsers"
    assert endpoint["handler_file"] == "controllers/usersController.js"
    assert endpoint["middleware"] == ["trace", "auth", "audit"]


def test_scan_repo_resolves_go_imported_handler_files(tmp_path):
    repo_root = tmp_path / "go-app"
    handlers_dir = repo_root / "internal" / "handlers"
    handlers_dir.mkdir(parents=True)

    (repo_root / "go.mod").write_text(
        "module example.com/go-app\n\ngo 1.22\n",
        encoding="utf-8",
    )
    (repo_root / "main.go").write_text(
        """
package main

import (
    handlers "example.com/go-app/internal/handlers"
    "github.com/gin-gonic/gin"
)

func main() {
    router := gin.New()
    api := router.Group("/api", auth)
    api.GET("/users", handlers.ListUsers)
}
""",
        encoding="utf-8",
    )
    (handlers_dir / "users.go").write_text(
        """
package handlers

import "github.com/gin-gonic/gin"

func ListUsers(c *gin.Context) {}
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoint = next(ep for ep in scan.api_endpoints if ep["path"] == "/api/users")

    assert endpoint["handler"] == "handlers.ListUsers"
    assert endpoint["handler_file"] == "internal/handlers/users.go"


def test_scan_repo_ignores_commented_falcon_routes(tmp_path):
    repo_root = tmp_path / "falcon-comments"
    controllers_dir = repo_root / "controllers"
    controllers_dir.mkdir(parents=True)

    (repo_root / "settings.py").write_text(
        """
API_PREFIX = '/api/v2'
""",
        encoding="utf-8",
    )
    (repo_root / "main.py").write_text(
        """
import falcon
import settings
from controllers import AuthController

app = falcon.App()
app.add_route(settings.API_PREFIX + '/login', AuthController.Login())
# app.add_route(settings.API_PREFIX + '/logout', AuthController.Logout())
""",
        encoding="utf-8",
    )
    (controllers_dir / "AuthController.py").write_text(
        """
class Login:
    def on_post(self, req, res):
        pass


class Logout:
    def on_post(self, req, res):
        pass
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    method_paths = {(ep["method"], ep["path"]) for ep in scan.api_endpoints}

    assert ("POST", "/api/v2/login") in method_paths
    assert ("POST", "/api/v2/logout") not in method_paths


def test_scan_repo_resolves_django_nested_includes_and_settings_prefixes(tmp_path):
    repo_root = tmp_path / "django-app"
    project_dir = repo_root / "project"
    refund_dir = repo_root / "OrderRefund"
    status_dir = repo_root / "OrderReturnStatus"
    project_dir.mkdir(parents=True)
    refund_dir.mkdir(parents=True)
    status_dir.mkdir(parents=True)

    (project_dir / "settings.py").write_text(
        """
APP_URL = "api/v2/"
ROOT_URLCONF = "project.urls"
""",
        encoding="utf-8",
    )
    (project_dir / "urls.py").write_text(
        '''
"""Example docs:
path("blog/", include("blog.urls"))
path("", views.home)
"""
from django.conf import settings
from django.urls import path, include
app_url = settings.APP_URL

urlpatterns = [
    path(app_url, include([
        path("orderrefund/", include("OrderRefund.urls")),
    ]))
]
''',
        encoding="utf-8",
    )
    (refund_dir / "urls.py").write_text(
        """
from django.urls import path, include
from django.views.decorators.csrf import csrf_exempt
from OrderRefund import views

urlpatterns = [
    path("order_return/", csrf_exempt(views.make_vinculum_order_return_request_wraper)),
    path("order_return_status/", include("OrderReturnStatus.urls")),
    path("get-prod-variants/<str:prod_slug>", csrf_exempt(views.get_prod_var_stocks)),
]
""",
        encoding="utf-8",
    )
    (refund_dir / "views.py").write_text(
        """
def make_vinculum_order_return_request_wraper(request):
    return None


def get_prod_var_stocks(request, prod_slug):
    return None
""",
        encoding="utf-8",
    )
    (status_dir / "urls.py").write_text(
        """
from django.urls import path
from django.views.decorators.csrf import csrf_exempt
from OrderReturnStatus import views

urlpatterns = [
    path("return/", csrf_exempt(views.return_status_update)),
]
""",
        encoding="utf-8",
    )
    (status_dir / "views.py").write_text(
        """
def return_status_update(request):
    return None
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoints = {
        (ep["path"], ep["handler"], ep["handler_file"]) for ep in scan.api_endpoints
    }
    paths = {ep["path"] for ep in scan.api_endpoints}

    assert (
        "/api/v2/orderrefund/order_return",
        "make_vinculum_order_return_request_wraper",
        "OrderRefund/views.py",
    ) in endpoints
    assert (
        "/api/v2/orderrefund/order_return_status/return",
        "return_status_update",
        "OrderReturnStatus/views.py",
    ) in endpoints
    assert (
        "/api/v2/orderrefund/get-prod-variants/{prod_slug}",
        "get_prod_var_stocks",
        "OrderRefund/views.py",
    ) in endpoints
    assert "/blog" not in paths
    assert "/" not in paths


def test_scan_repo_resolves_django_sync_wrapped_imported_views_and_datatables(tmp_path):
    repo_root = tmp_path / "django-pos"
    project_dir = repo_root / "project"
    order_dir = repo_root / "order"
    datatable_dir = order_dir / "datatables"
    project_dir.mkdir(parents=True)
    datatable_dir.mkdir(parents=True)

    (project_dir / "settings.py").write_text(
        """
ROOT_URLCONF = "project.urls"
""",
        encoding="utf-8",
    )
    (project_dir / "urls.py").write_text(
        """
from django.urls import include, path

urlpatterns = [
    path("orders/", include("order.urls")),
]
""",
        encoding="utf-8",
    )
    (repo_root / "POSAdmin").mkdir(parents=True)
    (repo_root / "POSAdmin" / "connection_handler.py").write_text(
        """
sync_to_async = None
""",
        encoding="utf-8",
    )
    (order_dir / "urls.py").write_text(
        """
from django.urls import path
from order import views as order_views
from order.datatables import orders_datatable
from POSAdmin.connection_handler import sync_to_async

urlpatterns = [
    path("ajax-online-order/", sync_to_async(order_views.AjaxOnlineOrderView.as_view(), thread_sensitive=False)),
    path("ajax-order-list/", sync_to_async(orders_datatable.AjaxOrderListView.as_view(), thread_sensitive=False)),
]
""",
        encoding="utf-8",
    )
    (order_dir / "views.py").write_text(
        """
from django.views.generic import View


class AjaxOnlineOrderView(View):
    async def post(self, request):
        pass
""",
        encoding="utf-8",
    )
    (datatable_dir / "orders_datatable.py").write_text(
        """
from django.views.generic import View


class AjaxOrderListView(View):
    def post(self, request):
        pass
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoints = {
        (ep["method"], ep["path"], ep["handler"], ep["handler_file"])
        for ep in scan.api_endpoints
    }

    assert (
        "POST",
        "/orders/ajax-online-order",
        "AjaxOnlineOrderView",
        "order/views.py",
    ) in endpoints
    assert (
        "POST",
        "/orders/ajax-order-list",
        "AjaxOrderListView",
        "order/datatables/orders_datatable.py",
    ) in endpoints


def test_scan_repo_resolves_django_multiline_imported_datatable_handlers(tmp_path):
    repo_root = tmp_path / "django-report"
    project_dir = repo_root / "project"
    report_dir = repo_root / "report"
    datatable_dir = report_dir / "datatables"
    project_dir.mkdir(parents=True)
    datatable_dir.mkdir(parents=True)

    (project_dir / "settings.py").write_text(
        """
ROOT_URLCONF = "project.urls"
""",
        encoding="utf-8",
    )
    (project_dir / "urls.py").write_text(
        """
from django.urls import include, path

urlpatterns = [
    path("reports/", include("report.urls")),
]
""",
        encoding="utf-8",
    )
    (repo_root / "POSAdmin").mkdir(parents=True)
    (repo_root / "POSAdmin" / "connection_handler.py").write_text(
        """
sync_to_async = None
""",
        encoding="utf-8",
    )
    (report_dir / "urls.py").write_text(
        """
from django.urls import path
from POSAdmin.connection_handler import sync_to_async
from report.datatables import (
    export_datatable,
)

urlpatterns = [
    path("ajax-export-logs/", sync_to_async(export_datatable.AjaxExportLogsView.as_view(), thread_sensitive=False)),
]
""",
        encoding="utf-8",
    )
    (datatable_dir / "export_datatable.py").write_text(
        """
from django.views.generic import View


class AjaxExportLogsView(View):
    def post(self, request):
        pass
""",
        encoding="utf-8",
    )

    scan = scan_repo(repo_root, deepcopy(DEFAULT_CONFIG))
    endpoints = {
        (ep["method"], ep["path"], ep["handler"], ep["handler_file"])
        for ep in scan.api_endpoints
    }

    assert (
        "POST",
        "/reports/ajax-export-logs",
        "AjaxExportLogsView",
        "report/datatables/export_datatable.py",
    ) in endpoints

def test_fastapi_detects_decorator_routes():
    content = """
from fastapi import FastAPI, Depends

app = FastAPI()

@app.get("/users")
def get_users():
    pass

@app.post("/users", response_model=User)
async def create_user(user: User):
    pass
"""
    endpoints = detect_endpoints(Path("main.py"), content, "python")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}
    
    assert ("GET", "/users", "get_users") in method_paths
    assert ("POST", "/users", "create_user") in method_paths

def test_fastapi_detects_router_routes():
    content = """
from fastapi import APIRouter

router = APIRouter()

@router.delete("/items/{item_id}")
async def delete_item(item_id: int):
    pass
"""
    endpoints = detect_endpoints(Path("items.py"), content, "python")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}
    
    assert ("DELETE", "/items/{item_id}", "delete_item") in method_paths

def test_fastapi_detects_api_route():
    content = """
from fastapi import FastAPI

app = FastAPI()

def common_handler():
    pass

app.add_api_route("/health", common_handler, methods=["GET", "POST"])
"""
    endpoints = detect_endpoints(Path("main.py"), content, "python")
    method_paths = {(ep.method, ep.path, ep.handler) for ep in endpoints}
    
    assert ("GET", "/health", "common_handler") in method_paths
    assert ("POST", "/health", "common_handler") in method_paths


def test_entry_points_detect_all_language_extensions(tmp_path):
    from deepdoc.config import DEFAULT_CONFIG
    from deepdoc.planner import scan_repo

    repo = tmp_path / "repo"
    repo.mkdir()

    (repo / "main.py").write_text("", encoding="utf-8")
    (repo / "app.ts").write_text("", encoding="utf-8")
    (repo / "server.js").write_text("", encoding="utf-8")
    (repo / "index.go").write_text("", encoding="utf-8")
    (repo / "main.php").write_text("", encoding="utf-8")
    (repo / "app.go").write_text("", encoding="utf-8")

    scan = scan_repo(repo, DEFAULT_CONFIG)
    entry_set = set(scan.entry_points)

    assert "main.py" in entry_set
    assert "app.ts" in entry_set
    assert "server.js" in entry_set
    assert "index.go" in entry_set
    assert "main.php" in entry_set
    assert "app.go" in entry_set


def test_fastapi_rejects_mock_patch_decorators():
    content = """
from unittest.mock import patch, Mock
import pytest

@patch("services.billing.charge")
def test_billing(mock_charge):
    pass

@pytest.fixture
def mock_client():
    return Mock()
"""
    endpoints = detect_endpoints(Path("test_billing.py"), content, "python")
    assert len(endpoints) == 0, f"Mock/patch decorators should not produce endpoints: {endpoints}"
