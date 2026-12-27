mod drill;
mod live;
mod network;
mod observe;
mod roster;
use anyhow::{ensure, Result};
use axum::{
    extract::{DefaultBodyLimit, Request, State},
    http::{header, StatusCode},
    middleware::{self, Next},
    response::{IntoResponse, Response},
    routing::{get, post},
    Json, Router,
};
use serde::Deserialize;
use serde_json::{json, Value};
use std::{path::Path, sync::Arc};
use uuid::Uuid;

const HOST: &str = "127.0.0.1:8817";
struct Console {
    token: String,
    roster: Value,
}
type App = Arc<Console>;

fn error(status: StatusCode, message: &str) -> Response {
    (status, Json(json!({"error":message}))).into_response()
}

async fn guard(State(app): State<App>, req: Request, next: Next) -> Response {
    let h = req.headers();
    if !h.get(header::HOST).is_some_and(|v| v == HOST)
        || h.get(header::ORIGIN)
            .is_some_and(|v| v != "http://127.0.0.1:8817")
        || (req.method() == "POST" && !h.get("x-run-key").is_some_and(|v| v == app.token.as_str()))
    {
        return error(
            StatusCode::FORBIDDEN,
            "Open the local console and refresh this page",
        );
    }
    let settings_page = req.uri().path() == "/wallet";
    let mut res = next.run(req).await;
    res.headers_mut()
        .insert(header::CACHE_CONTROL, "no-store".parse().unwrap());
    res.headers_mut().insert(
        header::CONTENT_SECURITY_POLICY,
        (if settings_page {
            "default-src 'self'; connect-src https:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
        } else {
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        }).parse()
            .unwrap(),
    );
    res.headers_mut()
        .insert(header::X_CONTENT_TYPE_OPTIONS, "nosniff".parse().unwrap());
    res
}

fn history(name: &str) -> Value {
    [".runs/rust", "rust/console/evidence"]
        .iter()
        .find_map(|dir| {
            let b = std::fs::read(format!("{dir}/{name}.json")).ok()?;
            serde_json::from_slice(&b).ok()
        })
        .unwrap_or(Value::Null)
}

async fn state(State(app): State<App>) -> Json<Value> {
    let network = network::read().await;
    let digest = drill::digest().unwrap_or_default();
    let release = std::fs::read(".runs/rust/live.json")
        .ok()
        .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
        .filter(|v| {
            !digest.is_empty() && v["digest"] == digest && v["receipt"]["txn_id"].is_string()
        });
    let empty = Value::Null;
    let cached = release.as_ref().unwrap_or(&empty);
    let can_run = live::configured(&digest)
        && network["nodes"].as_array().is_some_and(|nodes| {
            nodes
                .iter()
                .any(|node| node["name"] == "sentinel-us-west1-0-0" && node["ready"] == true)
                && nodes
                    .iter()
                    .filter(|node| node["role"] == "validator" && node["ready"] == true)
                    .count()
                    >= 4
        });
    let can_recover = can_run
        && network["nodes"].as_array().is_some_and(|nodes| {
            nodes
                .iter()
                .filter(|n| n["role"] == "sentinel" && n["ready"] == true)
                .count()
                == 2
        });
    let pinned = !app.roster["operators"].as_array().unwrap().is_empty();
    let info = if release.is_some() {
        "Saved local chain readback from the isolated evaluation network. This is historical evidence under one administrator."
    } else if digest.is_empty() {
        "Build the Rust applet before running the drill."
    } else {
        "Compiled Rust applet available. No matching local chain receipt has been recorded."
    };
    Json(
        json!({"token":app.token,"network":network,"operators":app.roster["operators"],
        "applet":{"policy_run":history("policy"),"saved_recovery":history("recovery"),"can_run":can_run,"can_recover":can_recover,"digest":digest,"info":info,"local_release":cached,
         "contract":if pinned{&app.roster["contract"]}else{&cached["contract"]},
         "case_id":if pinned{&app.roster["case_id"]}else{&cached["receipt"]["case_id"]}}}),
    )
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Reports {
    records: Vec<Value>,
}
async fn verify(
    State(app): State<App>,
    body: Result<Json<Reports>, axum::extract::rejection::JsonRejection>,
) -> Response {
    let Ok(Json(reports)) = body else {
        return error(
            StatusCode::BAD_REQUEST,
            "Provide a JSON array of signed reports in records",
        );
    };
    Json(roster::verify(&app.roster, &reports.records)).into_response()
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LiveAction {
    action: live::Action,
}

async fn execute(Json(input): Json<LiveAction>) -> Response {
    match live::execute(input.action).await {
        Ok(v) => Json(v).into_response(),
        Err(e) => error(StatusCode::BAD_GATEWAY, &e.to_string()),
    }
}

async fn policy() -> Response {
    match live::policy().await {
        Ok(v) => Json(v).into_response(),
        Err(e) => error(StatusCode::BAD_GATEWAY, &e.to_string()),
    }
}

async fn recover() -> Response {
    match tokio::time::timeout(std::time::Duration::from_secs(112), live::recover()).await {
        Ok(Ok(result)) => Json(result).into_response(),
        Ok(Err(e)) => error(StatusCode::BAD_GATEWAY, &e.to_string()),
        Err(_) => error(
            StatusCode::GATEWAY_TIMEOUT,
            "Recovery timed out. The release may have finalized.",
        ),
    }
}

async fn run() -> Response {
    match tokio::task::spawn_blocking(drill::run).await {
        Ok(Ok(v)) => Json(v).into_response(),
        Ok(Err(e)) => error(StatusCode::INTERNAL_SERVER_ERROR, &format!("{e:#}")),
        _ => error(StatusCode::INTERNAL_SERVER_ERROR, "Local drill interrupted"),
    }
}
fn router(app: App) -> Router {
    Router::new()
        .route(
            "/",
            get(|| async { axum::response::Html(include_str!("../web/index.html")) }),
        )
        .route(
            "/style.css",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "text/css")],
                    include_str!("../web/style.css"),
                )
            }),
        )
        .route(
            "/app.js",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "text/javascript")],
                    include_str!("../web/app.js"),
                )
            }),
        )
        .route(
            "/icons.svg",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "image/svg+xml")],
                    include_str!("../../../web/icons.svg"),
                )
            }),
        )
        .route(
            "/mark.svg",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "image/svg+xml")],
                    include_str!("../../../web/mark.svg"),
                )
            }),
        )
        .route(
            "/wallet",
            get(|| async { axum::response::Html(include_str!("../web/wallet.html")) }),
        )
        .route(
            "/wallet.js",
            get(|| async {
                (
                    [(header::CONTENT_TYPE, "text/javascript")],
                    include_str!("../web/wallet.js"),
                )
            }),
        )
        .route("/api/state", get(state))
        .route("/api/drill", post(run))
        .route("/api/live", post(execute))
        .route("/api/recover", post(recover))
        .route("/api/policy", post(policy))
        .route("/api/verify", post(verify))
        .layer(DefaultBodyLimit::max(1024 * 1024))
        .layer(middleware::from_fn_with_state(app.clone(), guard))
        .with_state(app)
}
#[tokio::main]
async fn main() -> Result<()> {
    let args: Vec<_> = std::env::args().skip(1).collect();
    if !args.is_empty() && args != ["serve"] {
        return observe::cli(&args).await;
    }
    ensure!(
        Path::new("rust/console/Cargo.toml").is_file(),
        "Run the server from the writ-live repository root"
    );
    let state = Arc::new(Console {
        token: Uuid::new_v4().to_string(),
        roster: roster::load(Path::new("operators.local.json"))?,
    });
    let listener = tokio::net::TcpListener::bind(HOST).await?;
    println!("Writ operator demo at http://{HOST}/");
    axum::serve(listener, router(state)).await?;
    Ok(())
}
