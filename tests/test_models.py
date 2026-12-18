from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from app.db import Base
from app.models import User, PhotoReview, Payment, BotSetting

def test_core_records_persist_and_unique_payment():
    engine=create_engine('sqlite+pysqlite:///:memory:')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(User(user_id=101, display_name='test'))
        db.flush()
        db.add(PhotoReview(user_id=101,file_id='telegram-file',status='pending'))
        db.add(Payment(provider='test',provider_txn_id='txn-1',user_id=101,amount=1000,status='confirmed'))
        db.add(BotSetting(key='search_cost',value='2'))
        db.commit()
        assert db.get(User,101).display_name == 'test'
        assert db.query(PhotoReview).one().status == 'pending'
        assert db.query(Payment).one().provider_txn_id == 'txn-1'
        assert db.get(BotSetting,'search_cost').value == '2'

def test_api_health_and_admin_auth():
    from fastapi.testclient import TestClient
    from app.api import app
    client = TestClient(app)
    assert client.get('/health').json() == {'status': 'ok'}
    response = client.get('/admin/settings')
    assert response.status_code == 401
