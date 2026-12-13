client.post("/api/v1/auth/register", json={"email": "admin@example.com", "password": "password123"})
token = client.post("/api/v1/auth/login", json={"email": "admin@example.com", "password": "password123"}).json()["access_token"]
client.headers["Authorization"] = f"Bearer {token}"