import React, { useState, useRef } from 'react';
import StatusBar from '../components/StatusBar';
import arraivoLogo from '../assets/arraivo_welcome_logo.png';
import { User } from 'lucide-react';
import { saveUsername } from '../utils/userStorage';

export default function UsernameWelcomeScreen({ onComplete }) {
  const [usernameInput, setUsernameInput] = useState('');
  const [validationError, setValidationError] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const inputRef = useRef(null);

  const handleSubmit = (e) => {
    if (e) e.preventDefault();
    if (isSubmitting) return;

    const trimmed = usernameInput.trim();

    if (!trimmed) {
      setValidationError('Please enter a username to continue');
      if (inputRef.current) inputRef.current.focus();
      return;
    }

    if (trimmed.length < 2) {
      setValidationError('Username must be at least 2 characters');
      if (inputRef.current) inputRef.current.focus();
      return;
    }

    setIsSubmitting(true);
    setValidationError('');

    try {
      const saved = saveUsername(trimmed);
      if (saved) {
        // Pass trimmed saved username to parent to update state and navigate to HomeScreen
        onComplete(trimmed);
      } else {
        setValidationError('Could not save username. Please check device storage and retry.');
        setIsSubmitting(false);
      }
    } catch (err) {
      console.error('Error during username save:', err);
      setValidationError('Something went wrong saving your username. Please try again.');
      setIsSubmitting(false);
    }
  };

  const handleChange = (e) => {
    setUsernameInput(e.target.value);
    if (validationError) {
      setValidationError('');
    }
  };

  return (
    <div className="screen-welcome-onboarding" id="screen-username-welcome">
      <StatusBar theme="dark" />

      <div className="welcome-inner-container">
        {/* Arraivo Brand Logo */}
        <div className="welcome-logo-box">
          <img
            src={arraivoLogo}
            alt="Arraivo – Your Travel Alarm System"
            className="welcome-logo-img"
          />
        </div>

        {/* Welcome Headings */}
        <h1 className="welcome-title">Welcome to Arraivo 👋</h1>
        <p className="welcome-subtitle">Enter your username to continue</p>

        {/* Form */}
        <form onSubmit={handleSubmit} className="welcome-form" noValidate>
          <div
            className={`welcome-input-pill ${validationError ? 'has-error' : ''}`}
            onClick={() => inputRef.current?.focus()}
          >
            <User size={22} className="welcome-input-icon" strokeWidth={2.2} />
            <input
              ref={inputRef}
              type="text"
              className="welcome-input"
              placeholder="Username"
              value={usernameInput}
              onChange={handleChange}
              disabled={isSubmitting}
              autoFocus
              autoCapitalize="words"
              autoComplete="name"
              spellCheck="false"
              maxLength={30}
              id="input-onboarding-username"
            />
          </div>

          {validationError && (
            <div className="welcome-error-msg" role="alert" id="msg-username-error">
              {validationError}
            </div>
          )}

          <button
            type="submit"
            className="welcome-submit-btn"
            disabled={isSubmitting}
            id="btn-submit-username"
          >
            <span>{isSubmitting ? 'Saving...' : 'Submit →'}</span>
          </button>
        </form>
      </div>
    </div>
  );
}
