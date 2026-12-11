//! The loopback link between the server and this app (statspad/shell.py is the other end).
//!
//! An HTTP listener on 127.0.0.1 at a random port. Only the server this app started knows the address and the
//! token: both go to it in its environment (STATSPAD_SHELL_URL, STATSPAD_SHELL_TOKEN), never to disk. Every request
//! must carry the token in X-Statspad-Shell (compared in constant time); bodies are capped at 4 KB.
//!
//!   POST /hello            {"port", "pid", "version"}: the server is listening (the tray's readiness signal)
//!   GET  /update/state     what the tray knows, without asking GitHub: {"current", "auto", "automatic", "ready",
//!                          "last_check", "last_error"} (the server's Settings, setup and "Update ready" banner)
//!   GET  /update/check     is a newer Statspad out? (the Tauri updater; "ready" once it is downloaded and verified)
//!   POST /update/install   install the verified update (downloaded first if it isn't yet): stops the server
//!   GET  /update/auto      {"auto": bool}: is the automatic update check on (on unless the person turned it off)
//!   POST /update/auto      {"auto": bool}: turn it on or off (the Settings page; the server lets only its owner)

use std::io::Read;
use std::sync::Arc;
use std::thread;

use serde_json::{json, Value};
use tiny_http::{Header, Method, Request, Response, Server};

pub const TOKEN_HEADER: &str = "X-Statspad-Shell";
const BODY_LIMIT: u64 = 4096;

pub struct Reply {
    pub status: u16,
    pub body: Value,
}

impl Reply {
    pub fn ok(body: Value) -> Self {
        Reply { status: 200, body }
    }
    pub fn err(status: u16, kind: &str, msg: impl Into<String>) -> Self {
        Reply { status, body: json!({"error": msg.into(), "kind": kind}) }
    }
}

pub type Handler = Arc<dyn Fn(&str, &str, Value) -> Reply + Send + Sync>;

pub struct Link {
    pub url: String,
    pub token: String,
}

/// Start listening; requests are answered on their own threads (an install can take minutes).
pub fn serve(handler: Handler) -> std::io::Result<Link> {
    let server = Server::http("127.0.0.1:0").map_err(std::io::Error::other)?;
    let port = server.server_addr().to_ip().map(|a| a.port()).unwrap_or(0);
    let token = new_token()?;
    let link = Link { url: format!("http://127.0.0.1:{port}"), token: token.clone() };
    let token = Arc::new(token);
    thread::spawn(move || {
        for req in server.incoming_requests() {
            let (handler, token) = (handler.clone(), token.clone());
            thread::spawn(move || answer(req, &token, &handler));
        }
    });
    Ok(link)
}

fn answer(mut req: Request, token: &str, handler: &Handler) {
    let given = req
        .headers()
        .iter()
        .find(|h| h.field.equiv(TOKEN_HEADER))
        .map(|h| h.value.as_str().to_string())
        .unwrap_or_default();
    let reply = if !same(given.as_bytes(), token.as_bytes()) {
        Reply::err(403, "forbidden", "wrong or missing token")
    } else {
        let method = match req.method() {
            Method::Get => "GET",
            Method::Post => "POST",
            _ => "OTHER",
        };
        let path = req.url().split('?').next().unwrap_or("").to_string();
        let mut raw = String::new();
        let read = req.as_reader().take(BODY_LIMIT + 1).read_to_string(&mut raw);
        if read.is_err() || raw.len() as u64 > BODY_LIMIT {
            Reply::err(413, "bad_request", "body too large or not UTF-8")
        } else {
            let body = if raw.trim().is_empty() { Value::Null } else { serde_json::from_str(&raw).unwrap_or(Value::Null) };
            handler(method, &path, body)
        }
    };
    let data = reply.body.to_string();
    let header = Header::from_bytes(&b"Content-Type"[..], &b"application/json"[..]).expect("static header");
    let _ = req.respond(Response::from_string(data).with_status_code(reply.status).with_header(header));
}

/// Constant-time comparison (the length is not secret: tokens are always 64 hex characters).
pub fn same(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    a.iter().zip(b).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0
}

fn new_token() -> std::io::Result<String> {
    let mut b = [0u8; 32];
    getrandom::fill(&mut b).map_err(|e| std::io::Error::other(e.to_string()))?;
    Ok(b.iter().map(|x| format!("{x:02x}")).collect())
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::io::Write;
    use std::net::TcpStream;

    fn call(url: &str, method: &str, path: &str, token: Option<&str>, body: &str) -> (u16, String) {
        let addr = url.trim_start_matches("http://");
        let mut s = TcpStream::connect(addr).unwrap();
        let tok = token.map(|t| format!("{TOKEN_HEADER}: {t}\r\n")).unwrap_or_default();
        write!(s, "{method} {path} HTTP/1.1\r\nHost: {addr}\r\n{tok}Content-Length: {}\r\nConnection: close\r\n\r\n{body}",
               body.len()).unwrap();
        let mut out = String::new();
        s.read_to_string(&mut out).unwrap();
        let status = out[9..12].parse().unwrap();
        (status, out.split("\r\n\r\n").nth(1).unwrap_or("").to_string())
    }

    #[test]
    fn token_is_required_and_checked() {
        let link = serve(Arc::new(|m, p, b| Reply::ok(json!({"m": m, "p": p, "b": b})))).unwrap();
        assert!(link.url.starts_with("http://127.0.0.1:"));
        assert_eq!(link.token.len(), 64);
        assert_eq!(call(&link.url, "GET", "/update/check", None, "").0, 403);
        assert_eq!(call(&link.url, "GET", "/update/check", Some(&"0".repeat(64)), "").0, 403);
        let (status, body) = call(&link.url, "POST", "/hello", Some(&link.token), r#"{"port": 8790}"#);
        assert_eq!(status, 200);
        let v: Value = serde_json::from_str(&body).unwrap();
        assert_eq!(v["m"], "POST");
        assert_eq!(v["p"], "/hello");
        assert_eq!(v["b"]["port"], 8790);
    }

    #[test]
    fn big_bodies_are_refused() {
        let link = serve(Arc::new(|_, _, _| Reply::ok(Value::Null))).unwrap();
        let big = "x".repeat(5000);
        assert_eq!(call(&link.url, "POST", "/hello", Some(&link.token), &big).0, 413);
    }

    #[test]
    fn same_is_exact() {
        assert!(same(b"abc", b"abc"));
        assert!(!same(b"abc", b"abd"));
        assert!(!same(b"abc", b"ab"));
    }

    #[test]
    fn tokens_differ() {
        assert_ne!(new_token().unwrap(), new_token().unwrap());
    }
}
