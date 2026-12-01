import pandas as pd
import numpy as np
from sklearn.model_selection import train_test_split
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import accuracy_score, classification_report
import pickle
import os
from pathlib import Path

BACKEND_DIR = Path(__file__).resolve().parents[1]
DEFAULT_DATA_FILE = BACKEND_DIR / "app" / "data" / "sensor_data.csv"
DEFAULT_MODEL_FILE = BACKEND_DIR / "app" / "models" / "model.pkl"

def train_model(data_path=DEFAULT_DATA_FILE, model_path=DEFAULT_MODEL_FILE):
    print("Loading SCADA sensor data...")
    if not os.path.exists(data_path):
        raise FileNotFoundError(f"Dataset not found at {data_path}. Please run generate_data.py first.")
        
    df = pd.read_csv(data_path)
    
    # Define features and target
    features = ["Temperature", "Pressure", "Vibration", "Voltage", "Current"]
    target = "Fault"
    
    X = df[features]
    y = df[target]
    
    # Train test split
    X_train, X_test, y_train, y_test = train_test_split(X, y, test_size=0.2, random_state=42)
    
    print(f"Training data shape: {X_train.shape}")
    print(f"Testing data shape: {X_test.shape}")
    
    # Initialize Random Forest Classifier
    clf = RandomForestClassifier(n_estimators=100, random_state=42)
    clf.fit(X_train, y_train)
    
    # Predict and evaluate
    y_pred = clf.predict(X_test)
    acc = accuracy_score(y_test, y_pred)
    print(f"Model accuracy: {acc:.4f}")
    print("\nClassification Report:")
    print(classification_report(y_test, y_pred))
    
    # Save the model
    model_path = Path(model_path)
    model_path.parent.mkdir(parents=True, exist_ok=True)
    with open(model_path, "wb") as f:
        pickle.dump(clf, f)
        
    print(f"Successfully trained and saved Random Forest model to {model_path}")

if __name__ == "__main__":
    train_model()
