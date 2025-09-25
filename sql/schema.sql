CREATE TABLE users ( 
	user_id SERIAL PRIMARY KEY,
	telegram_id BIGINT UNIQUE,
	vip_until TIMESTAMP 
);

CREATE TABLE skills ( 
	skill_id SERIAL PRIMARY KEY,
	skill_name TEXT UNIQUE NOT NULL 
); 

CREATE TABLE search_profiles ( 
	profile_id SERIAL PRIMARY KEY, 
	user_id INT NOT NULL REFERENCES users(user_id) ON DELETE CASCADE, 
	slot SMALLINT NOT NULL, 
	profile_title TEXT, 
	consider_other_locations BOOLEAN NOT NULL DEFAULT FALSE, 
	profile_location TEXT, 
	profile_latitude DECIMAL(9,6), 
	profile_longitude DECIMAL(9,6), 
	wants_remote_only BOOLEAN NOT NULL DEFAULT FALSE, 
	min_salary INT, 
	skill_ids INT[] NOT NULL DEFAULT '{}'::INT[], 
	radius_step SMALLINT NOT NULL DEFAULT 0,
	updated_at TIMESTAMP NOT NULL DEFAULT NOW(),
	
	UNIQUE (user_id, slot), 
	CHECK (slot BETWEEN 1 AND 3), 
	CHECK (min_salary IS NULL OR min_salary >= 0) 
);
	
CREATE TABLE vacancies ( 
	vacancy_id SERIAL PRIMARY KEY, 
	title TEXT NOT NULL, 
	description TEXT, 
	url TEXT NOT NULL, 
	salary_min INT, 
	salary_max INT, 
	currency CHAR(3), 
	work_format TEXT, 
	is_remote BOOLEAN NOT NULL DEFAULT FALSE, employer_name TEXT,
	vacancy_location TEXT, 
	vacancy_latitude DECIMAL(9,6), 
	vacancy_longitude DECIMAL(9,6), 
	skill_ids INT[] NOT NULL DEFAULT '{}'::INT[], 
	
	UNIQUE (url), 
	CHECK (description IS NULL OR char_length(description) <= 3596), 
	CHECK (salary_min IS NULL OR salary_min >= 0), 
	CHECK (salary_max IS NULL OR salary_max >= 0), 
	CHECK (salary_min IS NULL OR salary_max IS NULL OR salary_min <= salary_max) 
);

CREATE TABLE viewed_vacancies ( 
	profile_id INT NOT NULL REFERENCES search_profiles(profile_id) ON DELETE CASCADE, 
	vacancy_id INT NOT NULL REFERENCES vacancies(vacancy_id) ON DELETE CASCADE, 
	is_liked BOOLEAN NOT NULL DEFAULT FALSE,
	viewed_at TIMESTAMP NOT NULL DEFAULT NOW(), 

	PRIMARY KEY (profile_id, vacancy_id)
);

CREATE TABLE currencies ( 
	currency CHAR(3) PRIMARY KEY, 
	rate_to_rub NUMERIC(12,6) NOT NULL, 
	updated_at TIMESTAMP NOT NULL DEFAULT NOW() 
);
