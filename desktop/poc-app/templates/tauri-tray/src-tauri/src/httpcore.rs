//! HTTP client core with basic/digest auth negotiation. No tauri types in here.

use diqwest::WithDigestAuth;
use reqwest::{header, Client, RequestBuilder, Response};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::time::Duration;

/// Max response body returned to the frontend.
pub const BODY_LIMIT: usize = 64 * 1024;

#[derive(Deserialize, Serialize, Clone, Copy, PartialEq, Eq, Debug, Default)]
#[serde(rename_all = "lowercase")]
pub enum Scheme {
    #[default]
    Auto,
    Basic,
    Digest,
}

/// Auth block as sent by the frontend. The password lives in the keyring under `secret_key`.
#[derive(Deserialize, Clone)]
pub struct AuthSpec {
    pub user: String,
    pub secret_key: String,
    #[serde(default)]
    pub scheme: Scheme,
}

#[derive(Deserialize)]
pub struct HttpReq {
    pub method: String,
    pub url: String,
    pub headers: Option<HashMap<String, String>>,
    pub body: Option<String>,
    pub auth: Option<AuthSpec>,
    /// Accept self-signed or invalid TLS certificates.
    #[serde(default)]
    pub insecure: bool,
    pub timeout_ms: Option<u64>,
}

#[derive(Serialize, Debug)]
pub struct HttpRes {
    pub status: u16,
    pub headers: HashMap<String, String>,
    /// Text body, cut at `BODY_LIMIT` bytes.
    pub body: String,
    pub truncated: bool,
}

/// Resolved credentials: user, password, scheme.
pub type Creds<'a> = (&'a str, &'a str, Scheme);

/// Build a client. `read_timeout` bounds stalls without capping endless streams.
pub fn client(insecure: bool, read_timeout: Option<Duration>) -> Result<Client, String> {
    let mut b = Client::builder()
        .connect_timeout(Duration::from_secs(8))
        .danger_accept_invalid_certs(insecure);
    if let Some(t) = read_timeout {
        b = b.read_timeout(t);
    }
    b.build().map_err(|e| format!("client: {e}"))
}

fn challenge_scheme(res: &Response) -> Option<Scheme> {
    let mut basic = false;
    for v in res.headers().get_all(header::WWW_AUTHENTICATE) {
        let s = v.to_str().unwrap_or("").trim_start().to_ascii_lowercase();
        if s.starts_with("digest") {
            return Some(Scheme::Digest);
        }
        if s.starts_with("basic") {
            basic = true;
        }
    }
    basic.then_some(Scheme::Basic)
}

/// Send a request, handling auth. `mk` must build a fresh request each call.
/// auto: plain first, then on 401 pick digest or basic from WWW-Authenticate.
pub async fn send_with_auth(
    mk: impl Fn() -> RequestBuilder,
    creds: Option<Creds<'_>>,
) -> Result<Response, String> {
    let Some((user, pass, scheme)) = creds else {
        return mk().send().await.map_err(|e| format!("request: {e}"));
    };
    let mut scheme = scheme;
    if scheme == Scheme::Auto {
        let first = mk().send().await.map_err(|e| format!("request: {e}"))?;
        if first.status() != reqwest::StatusCode::UNAUTHORIZED {
            return Ok(first);
        }
        scheme = challenge_scheme(&first).ok_or("401 without a usable WWW-Authenticate")?;
    }
    match scheme {
        Scheme::Digest => mk()
            .send_digest_auth((user, pass))
            .await
            .map_err(|e| format!("digest auth: {e}")),
        _ => mk()
            .basic_auth(user, Some(pass))
            .send()
            .await
            .map_err(|e| format!("request: {e}")),
    }
}

/// Run a full request and collect a size-limited text body.
pub async fn perform(req: &HttpReq, password: Option<String>) -> Result<HttpRes, String> {
    let method = reqwest::Method::from_bytes(req.method.to_ascii_uppercase().as_bytes())
        .map_err(|_| format!("bad method '{}'", req.method))?;
    let client = client(req.insecure, None)?;
    let timeout = Duration::from_millis(req.timeout_ms.unwrap_or(10_000));
    let mk = || {
        let mut b = client.request(method.clone(), &req.url).timeout(timeout);
        if let Some(h) = &req.headers {
            for (k, v) in h {
                b = b.header(k, v);
            }
        }
        if let Some(body) = &req.body {
            b = b.body(body.clone());
        }
        b
    };
    let creds = match (&req.auth, &password) {
        (Some(a), Some(p)) => Some((a.user.as_str(), p.as_str(), a.scheme)),
        (Some(a), None) => return Err(format!("no secret stored under '{}'", a.secret_key)),
        _ => None,
    };
    let mut res = send_with_auth(mk, creds).await?;
    let status = res.status().as_u16();
    let headers = res
        .headers()
        .iter()
        .map(|(k, v)| (k.to_string(), v.to_str().unwrap_or("").to_string()))
        .collect();
    let mut buf: Vec<u8> = Vec::new();
    let mut truncated = false;
    while let Some(chunk) = res.chunk().await.map_err(|e| format!("body: {e}"))? {
        let room = BODY_LIMIT - buf.len();
        if chunk.len() > room {
            buf.extend_from_slice(&chunk[..room]);
            truncated = true;
            break;
        }
        buf.extend_from_slice(&chunk);
        if buf.len() >= BODY_LIMIT {
            truncated = true;
            break;
        }
    }
    Ok(HttpRes {
        status,
        headers,
        body: String::from_utf8_lossy(&buf).into_owned(),
        truncated,
    })
}
